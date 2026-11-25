import asyncio
import logging
from fastmcp import Client
import pygame
import uvicorn
from queue import Queue
import threading
import time
import os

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

class MusicAgent:
    def __init__(self, logger: logging.Logger = None):
        self.mcp_client = Client(os.environ["MCP_SERVER_URL"])
        self.server = self.build_a2a_server()
        self.mixer = None
        self.music_list = Queue()
        self.stop_playing_event = threading.Event()
        self.music_manager_thread = threading.Thread(
            target=self.music_manager_threaded,
            args=(self.music_list, self.stop_playing_event),
            daemon=True)
        self.music_manager_thread.start()
        self.logger = logger
        asyncio.run(self.initialize_agent())

    async def initialize_agent(self):
        pygame.init()
        self.mixer = pygame.mixer
        self.mixer.init()

    async def finalize_agent(self):
        pygame.quit()

    def music_manager_threaded(self, music_queue: Queue, stop_event: threading.Event):
        
        while True:
            try:
                song = music_queue.get_nowait()
                self.mixer.music.load(song)
                #self.mixer.music.set_volume(0.7)
                self.mixer.music.play(-1)
            except Exception as e: # queue is Empty
                # check if it is a pygame.error Exception
                if isinstance(e, pygame.error):
                    self.logger.error(f"Error loading or playing the file: {e}")

                if stop_event.is_set():
                    break
                time.sleep(0.5)
        self.logger.info("Music manager thread exiting")


    async def add_new_song_to_play(self):
        self.music_list.put("C:\\root\\code\\go\\src\\github.com\\MarcRoyo\\robonomics2\\assistant\\agents\\MusicAgent\\music_data\\beliver.mp3")

    async def set_volume(self, volume: float):
        if 0.0 <= volume <= 1.0:
            self.mixer.music.set_volume(volume)
        else:
            self.logger.error("Volume must be between 0.0 and 1.0")

    async def invoke(self, message: str) -> str:
        if message == "posa-musica":
            await self.add_new_song_to_play()
        elif message == "para-musica":
            self.mixer.music.stop()
        elif message == "baixa-volum":
            await self.set_volume(0.1)
        elif message == "puja-volum":
            await self.set_volume(0.7)
        else:
            self.logger.error("Unknown command")
        return 'Hello World'

    def build_a2a_server(self) -> A2AStarletteApplication:

        skill = AgentSkill(
            id='music_player',
            name='Plays music',
            description='Plays a music file',
            tags=['music'],
            examples=['play music', 'play a song'],
        )

        extended_skill = AgentSkill(
            id='super_music_player',
            name='Returns a SUPER Play music',
            description='A more enthusiastic music player, only for authenticated users.',
            tags=['music', 'super', 'extended'],
            examples=['super hi', 'give me a super music experience'],
        )

        # This will be the public-facing agent card
        public_agent_card = AgentCard(
            name='Music Agent',
            description='Plays a music file',
            url='http://localhost:9999/',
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
                'name': 'Music Agent - Extended Edition',  # Different name for clarity
                'description': 'The full-featured music agent for authenticated users.',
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
            agent_executor=MusicAgentExecutor(self),
            task_store=InMemoryTaskStore(),
        )

        server = A2AStarletteApplication(
            agent_card=public_agent_card,
            http_handler=request_handler,
            extended_agent_card=specific_extended_agent_card,
        )

        return server

class MusicAgentExecutor(AgentExecutor):
    """Test AgentProxy Implementation."""

    def __init__(self, music_agent: MusicAgent):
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
        music_agent = MusicAgent(logger=logger)
        uvicorn.run(music_agent.server.build(), host='0.0.0.0', port=9999)
    except KeyboardInterrupt:
        music_agent.finalize_agent()
        print("Interrupted — exiting")

if __name__ == "__main__":
    main()
    




