import logging
import asyncio
import os
from telethon import TelegramClient
from utils.storage import Storage
from handlers.messages import setup_message_handlers
from handlers.commands import setup_command_handlers

logger = logging.getLogger(__name__)

class TeleShare:
    def __init__(self, api_id, api_hash, redirections_file, users_file, sessions_dir):
        self.api_id = api_id
        self.api_hash = api_hash
        self.sessions_dir = sessions_dir
        self.storage = Storage(redirections_file, users_file)
        self.clients = {}  # Dicionário para armazenar clientes ativos
    
    async def start_client(self, phone_number, bot_client=None):
        """Inicia um cliente para um número de telefone específico"""
        try:
            # Evita duplicação
            if phone_number in self.clients:
                logger.info(f"Cliente para {phone_number} já está ativo.")
                return True
            
            # Cria o nome de sessão baseado no número de telefone
            session_file = os.path.join(self.sessions_dir, f"{phone_number}")
            
            # Cria e inicia o cliente
            client = TelegramClient(session_file, self.api_id, self.api_hash)
            await client.connect()
            if not await client.is_user_authorized():
                # Solicita código de login (será tratado pelo bot)
                await client.send_code_request(phone_number)
                return client  # Retorna o cliente para o bot lidar com o código
            else:
                await client.start()
            
            # Configura manipuladores, passando o bot_client
            await setup_message_handlers(client, self.storage, bot_client)
            # Não configuramos comandos aqui, pois eles são do bot
            
            # Armazena o cliente
            self.clients[phone_number] = client
            
            logger.info(f"Cliente iniciado para {phone_number}")
            return True
        except Exception as e:
            logger.error(f"Erro ao iniciar cliente para {phone_number}: {e}")
            return False
    
    async def stop_client(self, phone_number):
        """Para um cliente específico"""
        if phone_number in self.clients:
            await self.clients[phone_number].disconnect()
            del self.clients[phone_number]
            logger.info(f"Cliente parado para {phone_number}")
            return True
        return False
    
    async def start_all_clients(self, bot_client=None):
        """Inicia todos os clientes configurados"""
        phone_numbers = self.storage.redirections.keys()
        
        for phone in phone_numbers:
            if phone not in self.clients:
                result = await self.start_client(phone, bot_client)
                if result is not True and result is not False:  # Retornou um client pendente
                    logger.info(f"Cliente {phone} aguardando código de autenticação.")
    
    async def run(self, bot_client=None):
        """Executa o TeleShare"""
        await self.start_all_clients(bot_client)
        
        try:
            while True:
                await asyncio.sleep(1)
        except KeyboardInterrupt:
            logger.info("Desligando TeleShare...")
            await self.stop_all_clients()