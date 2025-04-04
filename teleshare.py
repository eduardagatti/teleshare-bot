# teleshare.py
import logging
import os
from telethon import TelegramClient
from handlers.messages import setup_message_handlers

logger = logging.getLogger(__name__)

class TeleShare:
    def __init__(self, api_id, api_hash):
        """Inicializa a classe TeleShare com API ID e Hash"""
        self.api_id = api_id
        self.api_hash = api_hash
        self.clients = {}
        self.session_dir = "sessions"
        
        # Criar diretório de sessões, se não existir
        if not os.path.exists(self.session_dir):
            os.makedirs(self.session_dir)
    
    async def start_client(self, phone_number):
        """Inicia ou autentica um cliente para um número de telefone"""
        # Se o cliente já está ativo, retorna ele
        if phone_number in self.clients:
            logger.info(f"Cliente para {phone_number} já está ativo")
            return self.clients[phone_number]
        
        # Criar novo cliente
        client = TelegramClient(
            os.path.join(self.session_dir, phone_number),
            self.api_id,
            self.api_hash,
            device_model="TeleShare Bot",
            system_version="1.0",
            app_version="1.0"
        )
        client.teleshare = self
        
        # Verifica se o cliente já está autenticado
        try:
            await client.connect()
            
            # Verifica se já está autenticado
            if await client.is_user_authorized():
                logger.info(f"Sessão existente carregada para {phone_number}")
                await setup_message_handlers(client, self.storage)
                self.clients[phone_number] = client
                return True
            
            # Se não estiver autenticado, iniciar processo de login
            logger.info(f"Sessão não autenticada para {phone_number}, enviando código")
            sent_code = await client.send_code_request(phone_number)
            logger.info(f"Código de autenticação enviado para {phone_number}")
            self.clients[phone_number] = client
            return client  # Retorna o cliente para autenticação manual
            
        except Exception as e:
            logger.error(f"Erro ao iniciar cliente para {phone_number}: {e}")
            await client.disconnect()
            return None
    
    def set_storage(self, storage):
        """Define a instância de Storage para uso nos handlers"""
        self.storage = storage
    
    async def stop_all_clients(self):
        """Para todos os clientes ativos"""
        for phone, client in list(self.clients.items()):
            try:
                await client.disconnect()
                logger.info(f"Cliente {phone} desconectado")
            except Exception as e:
                logger.error(f"Erro ao desconectar cliente {phone}: {e}")
            finally:
                self.clients.pop(phone, None)