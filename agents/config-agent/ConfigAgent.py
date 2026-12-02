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
    AgentSkill,
)

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.utils import new_agent_text_message

from pymilvus import MilvusClient, DataType, model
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
        self.milvus_client = MilvusClient("http://milvus-standalone:19530")
        self.embedding_fn = model.DefaultEmbeddingFunction()
        self.schema = None
        self.index_params = None
        self.logger = logger
        asyncio.run(self.initialize_agent())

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
        new_id = self.create_embeddings_of_type("hora", 0, insert_into_db=insert_into_db)
        new_id = self.create_embeddings_of_type("temps", new_id, insert_into_db=insert_into_db)
        new_id = self.create_embeddings_of_type("musica", new_id, insert_into_db=insert_into_db)
        new_id = self.create_embeddings_of_type("para-musica", new_id, insert_into_db=insert_into_db)
        new_id = self.create_embeddings_of_type("index", new_id, insert_into_db=insert_into_db)
        self.create_embeddings_of_type("train", new_id, insert_into_db=insert_into_db)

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


    async def invoke(self, message: str) -> str:
        if message == "indexa":
            await self.start_new_indexing()
        elif message == "train":
            await self.start_new_training()
        else:
            self.logger.info("Unknown command")
        return 'Hello World'

    def build_a2a_server(self) -> A2AStarletteApplication:

        skill = AgentSkill(
            id='configurator',
            name='configures the framework',
            description='Configures the framework',
            tags=['config'],
            examples=['configure', 'index database'],
        )

        extended_skill = AgentSkill(
            id='super_configurator',
            name='SUPER configurator of the framework',
            description='A more enthusiastic configurator, only for authenticated users.',
            tags=['config', 'super', 'extended'],
            examples=['super config', 'super index database'],
        )

        # This will be the public-facing agent card
        public_agent_card = AgentCard(
            name='Config Agent',
            description='configures the framework',
            url='http://localhost:9998/',
            version='1.0.0',
            default_input_modes=['text'],
            default_output_modes=['text'],
            capabilities=AgentCapabilities(streaming=True),
            skills=[skill],  # Only the basic skill for the public card
            supports_authenticated_extended_card=True,
        )

        # This will be the authenticated extended agent card
        # It includes the additional 'extended_skill'
        specific_extended_agent_card = public_agent_card.model_copy(
            update={
                'name': 'Config Agent - Extended Edition',  # Different name for clarity
                'description': 'The full-featured config agent for authenticated users.',
                'version': '1.0.1',  # Could even be a different version
                # Capabilities and other fields like url, default_input_modes, default_output_modes,
                # supports_authenticated_extended_card are inherited from public_agent_card unless specified here.
                'skills': [
                    skill,
                    extended_skill,
                ],  # Both skills for the extended card
            }
        )

        request_handler = DefaultRequestHandler(
            agent_executor=ConfigAgentExecutor(self),
            task_store=InMemoryTaskStore(),
        )

        server = A2AStarletteApplication(
            agent_card=public_agent_card,
            http_handler=request_handler,
            extended_agent_card=specific_extended_agent_card,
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
        print(f"Context: {context}")
        print(f"Message received: {context.message.parts[0].root.text}")
        result = await self.agent.invoke(context.message.parts[0].root.text)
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
        uvicorn.run(config_agent.server.build(), host='0.0.0.0', port=9998)
    except KeyboardInterrupt:
        config_agent.finalize_agent()
        print("Interrupted — exiting")

if __name__ == "__main__":
    main()
    
    




