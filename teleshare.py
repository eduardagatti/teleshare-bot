import logging
import asyncio
import os
from telethon import TelegramClient, functions
from utils.storage import Storage
from handlers.messages import setup_message_handlers
from handlers.commands import setup_command_handlers

logger = logging.getLogger(__name__)

class TeleShare:
    def __init__(self, api_id, api_hash, redirections_file, users_file, sessions_dir, bot_client=None):
        self.api_id = api_id
        self.api_hash = api_hash
        self.sessions_dir = sessions_dir
        self.storage = Storage(redirections_file, users_file)
        self.clients = {}  # Dicionário para armazenar clientes ativos
        self.bot_client = bot_client  # Cliente do bot para notificações
    
    async def start_client(self, phone_number):
        """Inicia um cliente para um número de telefone específico"""
        max_retries = 3
        retry_delay = 5  # segundos
        for attempt in range(max_retries):
            try:
                # Evita duplicação
                if phone_number in self.clients:
                    logger.info(f"Cliente para {phone_number} já está ativo.")
                    return True
                
                # Verifica integridade do arquivo de sessão
                session_file = os.path.join(self.sessions_dir, f"{phone_number}")
                if os.path.exists(session_file):
                    try:
                        with open(session_file, 'rb') as f:
                            f.read(1)  # Tenta ler para garantir que não está corrompido
                    except Exception as e:
                        logger.warning(f"Arquivo de sessão corrompido para {phone_number}: {e}. Removendo...")
                        os.remove(session_file)
                
                # Cria e inicia o cliente
                client = TelegramClient(
                    session_file,
                    self.api_id,
                    self.api_hash,
                    connection_retries=None,  # Tenta reconectar indefinidamente
                    auto_reconnect=True,
                    timeout=60  # Timeout maior para conexões lentas
                )
                await client.connect()
                if not await client.is_user_authorized():
                    # Solicita código de login (será tratado pelo bot)
                    await client.send_code_request(phone_number)
                    return client  # Retorna o cliente para o bot lidar com o código
                else:
                    await client.start()
                
                # Configura manipuladores
                await setup_message_handlers(client, self.storage)
                # Não configuramos comandos aqui, pois eles são do bot
                
                # Armazena o cliente
                self.clients[phone_number] = client
                
                logger.info(f"Cliente iniciado para {phone_number}")
                return True
            except Exception as e:
                logger.error(f"Tentativa {attempt + 1}/{max_retries} falhou para {phone_number}: {e}")
                if attempt < max_retries - 1:
                    await asyncio.sleep(retry_delay)
                else:
                    logger.error(f"Não foi possível iniciar cliente para {phone_number} após {max_retries} tentativas.")
                    return False
    
    async def stop_client(self, phone_number):
        """Para um cliente específico"""
        if phone_number in self.clients:
            try:
                await self.clients[phone_number].disconnect()
                logger.info(f"Cliente parado para {phone_number}")
            except Exception as e:
                logger.error(f"Erro ao parar cliente {phone_number}: {e}")
            finally:
                del self.clients[phone_number]
            return True
        return False
    
    async def start_all_clients(self):
        """Inicia todos os clientes configurados"""
        phone_numbers = self.storage.redirections.keys()
        max_concurrent = 10  # Limite de clientes simultâneos
        for i, phone in enumerate(phone_numbers):
            if len(self.clients) >= max_concurrent:
                logger.warning(f"Limite de {max_concurrent} clientes atingido. Ignorando {phone}.")
                continue
            if phone not in self.clients:
                result = await self.start_client(phone)
                if result is not True and result is not False:  # Retornou um client pendente
                    logger.info(f"Cliente {phone} aguardando código de autenticação.")
    
    async def stop_all_clients(self):
        """Para todos os clientes ativos"""
        for phone in list(self.clients.keys()):
            await self.stop_client(phone)
    
    async def run(self):
        """Executa o TeleShare"""
        await self.start_all_clients()
        
        try:
            while True:
                for phone, client in list(self.clients.items()):
                    try:
                        if not client.is_connected():
                            logger.warning(f"Cliente {phone} desconectado. Tentando reconectar...")
                            await client.connect()
                            if not await client.is_user_authorized():
                                logger.error(f"Cliente {phone} não autorizado. Removendo...")
                                # Notificar usuário
                                if self.bot_client:
                                    try:
                                        user_id = (await client.get_me()).id
                                        await self.bot_client.send_message(
                                            user_id,
                                            f"Sua sessão para {phone} foi desconectada. Use /connect para reconectar."
                                        )
                                    except Exception as e:
                                        logger.error(f"Erro ao notificar usuário {phone}: {e}")
                                await self.stop_client(phone)
                            else:
                                logger.info(f"Cliente {phone} reconectado com sucesso.")
                        else:
                            # Enviar um ping leve para manter a conexão ativa
                            await client(functions.updates.GetStateRequest())
                    except Exception as e:
                        logger.error(f"Erro ao verificar/reconectar cliente {phone}: {e}")
                await asyncio.sleep(60)  # Verifica a cada 60 segundos
        except KeyboardInterrupt:
            logger.info("Desligando TeleShare...")
            await self.stop_all_clients()