from pathlib import Path
from urllib.request import urlopen
from http.client import HTTPException
from domain_registry import domains_endpoint
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import asyncio
import logging
import os
from fastmcp import Client
import uvicorn
from queue import Queue
import threading
import time

from a2a.server.apps import A2AStarletteApplication
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentExtension,
    AgentSkill,
    Part, DataPart,
)

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.utils import new_agent_text_message

from functools import cached_property
from pymilvus import MilvusClient, DataType
import json


class ConfigAgent:
    def __init__(self, logger: logging.Logger = None):
        self.mcp_client = Client(os.environ["MCP_SERVER_URL"])
        self.server = self.build_a2a_server()
        self.jobs_list = Queue()
        self.stop_playing_event = threading.Event()
        self.jobs_manager_thread = threading.Thread(
            target=self.jobs_manager_threaded,
            args=(self.jobs_list, self.stop_playing_event),
            daemon=True)
        self.jobs_manager_thread.start()
        self.schema = None
        self.index_params = None
        self.logger = logger
        asyncio.run(self.initialize_agent())

    @cached_property
    def milvus_client(self):
        return MilvusClient("http://milvus-standalone:19530")

    @cached_property
    def embedding_fn(self):
        from pymilvus import model
        return model.DefaultEmbeddingFunction()

    async def initialize_agent(self):
        self.logger.info("initializing agent")

    async def finalize_agent(self):
        self.logger.info("finalizing agent")

    def create_schema(self):
        # 3.1. Create schema
        schema = MilvusClient.create_schema(
            auto_id=False,
            enable_dynamic_field=True,
        )

        # 3.2. Add fields to schema
        schema.add_field(field_name="id", datatype=DataType.INT64, is_primary=True)
        schema.add_field(field_name="vector", datatype=DataType.FLOAT_VECTOR, dim=768)
        schema.add_field(field_name="text", datatype=DataType.VARCHAR, max_length=512)
        schema.add_field(field_name="subject", datatype=DataType.VARCHAR, max_length=512)

        # 3.3. Prepare index parameters
        index_params = self.milvus_client.prepare_index_params()

        # 3.4. Add indexes
        index_params.add_index(
            field_name="id",
            index_type="AUTOINDEX"
        )

        index_params.add_index(
            field_name="vector", 
            index_type="AUTOINDEX",
            metric_type="IP"
        )

        self.schema = schema
        self.index_params = index_params

    def create_collection(self):
        # 3.5. Create a collection with the index loaded simultaneously
        self.milvus_client.create_collection(
            collection_name="intents",
            schema=self.schema,
            index_params=self.index_params
        )

        res = self.milvus_client.get_load_state(
            collection_name="intents"
        )

        self.logger.info(res)

    def create_embeddings_of_type(self, type_name: str, initial_id: int = 0, insert_into_db: bool = True) -> int:
        docs = []
        
        with open(f"data/{type_name}.json", mode="r", encoding="utf-8") as read_file:
            json_data = json.load(read_file)
            for x in json_data["utterances"]:
                self.logger.info(f"line: {x}")
                docs.append(x.strip())
        vectors = self.embedding_fn.encode_documents(docs)
        # The output vector has 768 dimensions, matching the collection that we just created.
        self.logger.info(f"Dim: {self.embedding_fn.dim}, {vectors[0].shape}")  # Dim: 768 (768,)

        data = []

        last_id = initial_id
        for i in range(len(vectors)):
            data.append({
                "id": i + initial_id,
                "vector": vectors[i],
                "text": docs[i],
                "subject": type_name
            })
            last_id = i + initial_id

        self.logger.info(f"Data has {len(data)} entities, each with fields: {data[0].keys()}")
        for i in range(len(data)):
            row = data[i]
            self.logger.info(f"Entity:{i} id: {row["id"]} text: {row["text"]} subject: {row["subject"]}")
        self.logger.info(f"Vector dim: {len(data[0]["vector"])}")

        if insert_into_db:
            res = self.milvus_client.insert(
                collection_name="intents",
                data=data
            )
            self.logger.info(f"Insert result: {res}")
        return last_id + 1

    def create_all_embeddings(self, insert_into_db: bool = True):
        new_id = 0
        for path in sorted(Path("data").glob("*.json")):
            new_id = self.create_embeddings_of_type(path.stem, new_id, insert_into_db=insert_into_db)

    def jobs_manager_threaded(self, jobs_queue: Queue, stop_event: threading.Event):
        
        while True:
            try:
                new_job = jobs_queue.get_nowait()
                if new_job == "indexa":
                    self.logger.info("new job")
                    self.milvus_client.drop_collection(collection_name="intents")
                    self.logger.info("collection dropped")
                    self.create_schema()
                    self.logger.info("schema created")
                    self.create_collection()
                    self.logger.info("created collection")
                    self.create_all_embeddings()
                    self.logger.info("all embeddings created")
                elif new_job == "training":
                    asyncio.run(self.training())
                    self.logger.info("training finished")

            except Exception as e: # queue is Empty
                # check if it is a pygame.error Exception

                if stop_event.is_set():
                    break
                time.sleep(0.5)
        self.logger.info("Jobs manager thread exiting")

    async def training(self):
        true_positives = 0
        true_negatives = 0
        false_positives = 0
        false_negatives = 0
        try:
            for file_name in ["hora", "index", "musica", "para-musica", "temps", "train"]:
                with open(f"training/{file_name}.json", mode="r", encoding="utf-8") as read_file:
                    json_data = json.load(read_file)
                    for x in json_data["utterances"]:
                        subject = await self.vector_search(x)
                        self.logger.info(f"line: '{x}', obtained_subject: '{subject}', expected_subject: '{json_data["intent"]}'")
                        if subject == json_data["intent"]:
                            true_positives += 1
                        else:
                            false_negatives += 1
                with open(f"training/{file_name}_false.json", mode="r", encoding="utf-8") as read_file:
                    json_data = json.load(read_file)
                    for x in json_data["utterances"]:
                        subject = await self.vector_search(x)
                        self.logger.info(f"line: '{x}', obtained_subject: '{subject}', expected_subject: '{json_data["intent"]}'")
                        if subject != json_data["intent"]:
                            true_negatives += 1
                        else:
                            false_positives += 1

            precision = true_positives / (true_positives + false_positives)
            recall = true_positives / (true_positives + false_negatives)
            self.logger.info(f"Metrics obtained: precision - {precision}, recall - {recall}")
        except Exception as e:
            self.logger.exception("Failed in training: %s", e)
        

    async def vector_search(self, question) -> str:
        query_vectors = self.embedding_fn.encode_queries([question])

        res = self.milvus_client.search(
            collection_name="intents",  # target collection
            data=query_vectors,  # query vectors
            limit=2,  # number of returned entities
            output_fields=["text", "subject"],  # specifies fields to be returned
            search_params={"metric_type": "IP"} # to determine the similarity it will be used this metric
        )

        text_val = ""
        subject_val = ""
        try:
            if not res:
                raise ValueError("empty result")

            first = res[0]

            # If first is a dict-like
            if isinstance(first, dict):
                text_val = first.get("text", "")
                subject_val = first.get("subject", "")

            # If first is a list/tuple (e.g., list of hits), try to access its first element
            elif isinstance(first, (list, tuple)):
                candidate = first[0] if len(first) > 0 else {}
                if isinstance(candidate, dict):
                    text_val = candidate.get("text", "")
                    subject_val = candidate.get("subject", "")
                else:
                    text_val = getattr(candidate, "text", str(candidate))
                    subject_val = getattr(candidate, "subject", "")

            else:
                # Try attribute access as a last resort
                text_val = getattr(first, "text", None)
                subject_val = getattr(first, "subject", None)
                if text_val is None:
                    text_val = str(first)
            

        except Exception as e:
            self.logger.exception("Failed to extract text/subject from Milvus result: %s", e)
        return subject_val

    async def start_new_indexing(self):
        self.jobs_list.put("indexa")
        self.logger.info("indexing initiated")

    async def start_new_training(self):
        self.jobs_list.put("training")
        self.logger.info("training initiated")


    async def current_weather(self):
        now = datetime.now(timezone.utc)
        try:
            async with self.mcp_client as client:
                result = await client.call_tool("query_web_scrapping_data", {
                    "start_time": (now - timedelta(days=1)).isoformat(),
                    "end_time": now.isoformat(),
                    "data_type": "temperature",
                }, timeout=10)
            rows = result.structured_content["data"]
            if rows:
                latest = max(rows, key=lambda row: row["capture_time"])
                return f"Temperatura ({latest['data_key']}): {latest['data_value']} · {latest['capture_time']}"
        except Exception:
            self.logger.exception("Weather query failed")
        return "No hi ha dades meteorològiques disponibles."

    @staticmethod
    def semantic_ready():
        try:
            with urlopen("http://milvus-standalone:9091/healthz", timeout=2) as response:
                return response.status == 200
        except (OSError, HTTPException):
            return False

    async def invoke(self, message: str) -> str:
        if message in ("indexa", "train") and not await asyncio.to_thread(self.semantic_ready):
            return "Milvus no està disponible. No s’ha iniciat la tasca. Executa task semantic:up a ermes-stack."
        if message == "indexa":
            await self.start_new_indexing()
            return "He iniciat la indexació."
        if message == "train":
            await self.start_new_training()
            return "He iniciat l’entrenament."
        if message == "get_time":
            return datetime.now(ZoneInfo("Europe/Madrid")).strftime("Ara són les %H:%M del %d/%m/%Y.")
        if message == "get_weather":
            return await self.current_weather()
        return "Acció desconeguda."

    def build_a2a_server(self) -> A2AStarletteApplication:

        skills = [
            AgentSkill(id="manage_backups", name="Còpies de seguretat d’Ermes",
                description="Open backup management to create, restore or list Ermes Delta backups. No changes until confirmation.",
                tags=["backup", "restore", "system"],
                examples=[
                    "vull crear una nova copia de seguretat de Ermes",
                    "Vull crear una còpia de seguretat d’Ermes",
                    "vull restaurar una copia de seguretat",
                    "digues els backups que tinc al meu disc dur",
                    "Crear o restaurar una copia de seguridad",
                    "List my backups on disk", "Back up Ermes", "Restore an Ermes backup",
                ],
            ),
            AgentSkill(id="indexa", name="Indexar dades", description="Rebuild the intent index.",
                tags=["config", "requires:confirmation"],
                examples=[
                    "Indexa les dades",
                    "Refés l'índex",
                    "Reconstruye el índice de intenciones",
                    "Rebuild the index",
                ],
            ),
            AgentSkill(id="train", name="Entrenar el model", description="Start model training.",
                tags=["config", "requires:confirmation"],
                examples=[
                    "Entrena el model",
                    "Inicia l'entrenament",
                    "Entrena el modelo",
                    "Train the model",
                ],
            ),
            AgentSkill(id="get_time", name="Hora local", description="Current date and time in Madrid.",
                tags=["time"],
                examples=[
                    "Quina hora és?",
                    "Digues l'hora de Madrid",
                    "Dime la hora local",
                    "Tell me the local time",
                    "Quin dia és avui?",
                    "¿Qué fecha es hoy en Madrid?",
                    "What time is it in Madrid?",
                ],
            ),
            AgentSkill(id="get_weather", name="Temps actual", description="Latest temperature reading.",
                tags=["weather"],
                examples=[
                    "Quin temps fa?",
                    "Indica la temperatura actual",
                    "Dime la temperatura",
                    "What is the temperature now?",
                    "Quants graus fa?",
                    "¿Qué tiempo hace ahora?",
                    "How warm is it outside?",
                ],
            ),
        ]
        domains = {
            "manage_backups": "config",
            "get_time": "time",
            "get_weather": "weather",
            "indexa": "config",
            "train": "config",
        }
        metadata = {
            "domain": "config",
            "skills": {
                skill.id: {
                    "domain": domains[skill.id],
                    "outputs": [{"name": "response", "type": "common.text.v1"}],
                    "effects": [{"id": "job_queued", "description": skill.description}]
                    if "config" in skill.tags else [],
                    "execution": {
                        "side_effect": "write" if "config" in skill.tags else "read",
                        "idempotent": "config" not in skill.tags,
                        "requires_confirmation": "requires:confirmation" in skill.tags,
                    },
                } for skill in skills
            },
        }
        public_agent_card = AgentCard(
            name="Config Agent",
            description="Config services",
            url=os.getenv("CONFIG_AGENT_URL") or "http://localhost:9998/",
            version="1.0.0",
            default_input_modes=["text", "application/json"],
            default_output_modes=["text"],
            capabilities=AgentCapabilities(streaming=False, extensions=[
                AgentExtension(uri="urn:ermes:skills:v1", params=metadata),
                AgentExtension(uri="urn:ermes:activities:v1", params={"activities": [{
                    "version": 1, "type": "system.backups", "locale": "ca", "icon": "list",
                    "label": "Crear, restaurar o consultar còpies de seguretat",
                    "description": "Administrar les còpies de les taules Delta d’Ermes.",
                    "skills": ["manage_backups"], "workspaces": ["backups"],
                }]}),
            ]),
            skills=skills,
        )

        request_handler = DefaultRequestHandler(
            agent_executor=ConfigAgentExecutor(self),
            task_store=InMemoryTaskStore(),
        )

        server = A2AStarletteApplication(
            agent_card=public_agent_card,
            http_handler=request_handler,
        )

        return server

class ConfigAgentExecutor(AgentExecutor):
    """Test AgentProxy Implementation."""

    def __init__(self, music_agent: ConfigAgent):
        self.agent = music_agent

    async def execute(
        self,
        context: RequestContext,
        event_queue: EventQueue,
    ) -> None:
        command = next((part.root.data.get("skill") for part in context.message.parts
                        if isinstance(part.root, DataPart)), context.get_user_input())
        if command == "manage_backups":
            message = new_agent_text_message(
                "Obre Còpies per consultar, crear o restaurar una còpia de seguretat. "
                "Cal confirmar cada creació o restauració."
            )
            message.parts.append(Part(root=DataPart(data={"urn:ermes:workspace:v1": {
                "version": 1, "activity": "system.backups", "type": "backups", "scope": "system",
                "title": "Còpies de seguretat", "short_title": "Còpies",
                "description": "Taules Delta d’Ermes", "components": [{"type": "backups"}],
                "ttl_s": 120,
            }})))
            await event_queue.enqueue_event(message)
            return
        result = await self.agent.invoke(command)
        await event_queue.enqueue_event(new_agent_text_message(result))

    async def cancel(
        self, context: RequestContext, event_queue: EventQueue
    ) -> None:
        raise Exception('cancel not supported')

def main():
    hdr = logging.FileHandler(filename='output.log', encoding='utf-8')
    hdr.setFormatter(logging.Formatter('[%(asctime)s] thread=%(thread)s:%(levelname)s: %(message)s'))
    logger = logging.getLogger(__name__)
    logger.addHandler(hdr)
    logger.setLevel(logging.DEBUG)
    try:
        config_agent = ConfigAgent(logger=logger)
        app = config_agent.server.build()
        app.add_route("/domains", domains_endpoint, methods=["GET"])
        uvicorn.run(app, host="0.0.0.0", port=9998)
    except KeyboardInterrupt:
        config_agent.finalize_agent()
        print("Interrupted — exiting")

if __name__ == "__main__":
    main()
    
    




