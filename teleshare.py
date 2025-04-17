import logging
import asyncio
import os
import time
from telethon import TelegramClient, functions
from telethon.sessions import StringSession
from utils.storage import Storage
from handlers.messages import setup_message_handlers
from handlers.commands import setup_command_handlers
from session_storage import SessionStorage

logger = logging.getLogger(__name__)

class TeleShare:
    def __init__(self, api_id, api_hash, redirections_file, users_file, sessions_dir, database_url=None, bot_client=None):
        self.api_id = api_id
        self.api_hash = api_hash
        self.sessions_dir = sessions_dir
        self.storage = Storage(redirections_file, users_file)
        self.clients = {}  # Dicionário para armazenar clientes ativos
        self.bot_client = bot_client  # Cliente do bot para notificações
        self.pending_clients = {}  # Para armazenar clientes pendentes de autenticação
        
        # Inicializar armazenamento de sessões com DATABASE_URL
        self.session_storage = SessionStorage(database_url)
    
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
                
                # Recuperar sessão do armazenamento
                session_string = self.session_storage.get_session(phone_number)
                
                # Criar e iniciar o cliente
                client = TelegramClient(
                    StringSession(session_string) if session_string else StringSession(),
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
                    self.pending_clients[phone_number] = client
                    return client  # Retorna o cliente para o bot lidar com o código
                else:
                    await client.start()
                
                # Salvar a sessão atualizada
                session_string = client.session.save()
                self.session_storage.save_session(phone_number, session_string)
                logger.info(f"Sessão salva para {phone_number} após reconexão")
                
                # Configura manipuladores
                await setup_message_handlers(client, self.storage)
                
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
                # Salvar sessão antes de desconectar
                session_string = self.clients[phone_number].session.save()
                self.session_storage.save_session(phone_number, session_string)
                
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
        # Obtém todos os números de telefone que têm redirecionamentos configurados
        phone_numbers = list(self.storage.redirections.keys())
        max_concurrent = 10  # Limite de clientes simultâneos
        for phone in phone_numbers:
            if len(self.clients) >= max_concurrent:
                logger.warning(f"Limite de {max_concurrent} clientes atingido. Ignorando {phone}.")
                continue
            if phone not in self.clients:
                result = await self.start_client(phone)
                if isinstance(result, TelegramClient):  # Retornou um client pendente
                    self.pending_clients[phone] = result
                    logger.info(f"Cliente {phone} aguardando código de autenticação.")
    
    async def stop_all_clients(self):
        """Para todos os clientes ativos"""
        for phone in list(self.clients.keys()):
            await self.stop_client(phone)

    async def backup_all_data(self):
        """Faz backup manual de todas as sessões e redirecionamentos"""
        try:
            # Backup de sessões
            for phone, client in self.clients.items():
                session_string = client.session.save()
                self.session_storage.save_session(phone, session_string)
        
            # Backup do banco de dados de sessões
            self.session_storage.create_backup()
        
            # Backup de redirecionamentos
            self.session_storage.backup_redirections(self.storage.redirections)
        
            logger.info("Backup manual completo realizado com sucesso")
            return True
        except Exception as e:
            logger.error(f"Erro no backup manual: {e}")
            return False
    
    async def run(self):
        """Executa o TeleShare"""
        try:
            await self.start_all_clients()
            
            try:
                last_save_time = 0
                save_interval = 300  # Salvar a cada 5 minutos
                
                while True:
                    current_time = int(time.time())
                    should_save = current_time - last_save_time >= save_interval
                    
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
                                            user_id = None
                                            # Tentar obter ID do usuário do armazenamento
                                            # (você pode adicionar lógica para armazenar user_id)
                                            if user_id:
                                                await self.bot_client.send_message(
                                                    user_id,
                                                    f"Sua sessão para {phone} foi desconectada. Use /connect para reconectar."
                                                )
                                        except Exception as e:
                                            logger.error(f"Erro ao notificar usuário {phone}: {e}")
                                    await self.stop_client(phone)
                                else:
                                    logger.info(f"Cliente {phone} reconectado com sucesso.")
                                    # Salvar sessão após reconexão bem-sucedida
                                    session_string = client.session.save()
                                    self.session_storage.save_session(phone, session_string)
                            else:
                                # Enviar um ping leve para manter a conexão ativa
                                await client(functions.updates.GetStateRequest())
                                
                                # Salvar sessão periodicamente
                                if should_save:
                                    session_string = client.session.save()
                                    self.session_storage.save_session(phone, session_string)
                                    logger.debug(f"Salvo backup periódico da sessão para {phone}")
                        except Exception as e:
                            logger.error(f"Erro ao verificar/reconectar cliente {phone}: {e}")
                    
                    if should_save:
                        last_save_time = current_time
                    
                    await asyncio.sleep(60)  # Verifica a cada 60 segundos
            except KeyboardInterrupt:
                logger.info("Desligando TeleShare...")
            finally:
                # Salvar todas as sessões antes de desligar
                for phone, client in list(self.clients.items()):
                    try:
                        session_string = client.session.save()
                        self.session_storage.save_session(phone, session_string)
                    except Exception as e:
                        logger.error(f"Erro ao salvar sessão final para {phone}: {e}")
                await self.stop_all_clients()
        except Exception as e:
            logger.error(f"Erro crítico no TeleShare.run(): {e}")
            # Tentar reiniciar após um atraso
            await asyncio.sleep(10)
            await self.run()  # Tentar novamente