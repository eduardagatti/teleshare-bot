# teleshare.py
import logging
import os
from pyrogram import Client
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
        session_file = os.path.join(self.session_dir, f"{phone_number}.session")
        
        # Se o cliente já está ativo, retorna ele
        if phone_number in self.clients:
            logger.info(f"Cliente para {phone_number} já está ativo")
            return self.clients[phone_number]
        
        # Criar novo cliente
        client = Client(
            name=phone_number,
            api_id=self.api_id,
            api_hash=self.api_hash,
            workdir=self.session_dir
        )
        
        try:
            # Tentar iniciar o cliente com sessão existente
            await client.start()
            me = await client.get_me()
            if me.phone_number == phone_number:
                logger.info(f"Sessão existente carregada para {phone_number}")
                await setup_message_handlers(client, self.storage)
                client.teleshare = self
                self.clients[phone_number] = client
                return True  # Indica que o cliente foi iniciado com sessão salva
            else:
                await client.stop()
                logger.warning(f"Sessão para {phone_number} pertence a outro número")
                if os.path.exists(session_file):
                    os.remove(session_file)  # Remover sessão inválida
        except Exception as e:
            error_msg = str(e).lower()
            if "no such column: number" in error_msg or "database" in error_msg:
                logger.error(f"Sessão corrompida para {phone_number}. Removendo e iniciando nova autenticação.")
                if os.path.exists(session_file):
                    os.remove(session_file)
            elif "auth_key" not in error_msg:  # Ignorar erros de autenticação inicial
                logger.error(f"Erro ao tentar carregar sessão para {phone_number}: {e}")
            await client.stop()
        
        # Iniciar processo de autenticação manual
        try:
            await client.connect()
            sent_code = await client.send_code(phone_number)
            logger.info(f"Código de autenticação enviado para {phone_number}")
            client.teleshare = self
            self.clients[phone_number] = client
            return client  # Retorna o cliente para autenticação manual
        except Exception as e:
            logger.error(f"Erro ao iniciar cliente para {phone_number}: {e}")
            await client.stop()
            return None
    
    def set_storage(self, storage):
        """Define a instância de Storage para uso nos handlers"""
        self.storage = storage
    
    async def stop_all_clients(self):
        """Para todos os clientes ativos"""
        for phone, client in self.clients.items():
            try:
                await client.stop()
                logger.info(f"Cliente {phone} desconectado")
            except Exception as e:
                logger.error(f"Erro ao desconectar cliente {phone}: {e}")
        self.clients.clear()