#teleshare.py
import logging
import asyncio
import os
import time
from datetime import datetime, timezone, timedelta
from telethon import TelegramClient, functions, Button
from telethon.sessions import StringSession
from utils.storage import Storage
from handlers.messages import setup_message_handlers
from handlers.commands import setup_command_handlers
from session_storage import SessionStorage
from dateutil.tz import gettz

logger = logging.getLogger(__name__)

# Atualizado em 28/11/2025: Versão com DEBUG DETALHADO DE BOTÕES

class TeleShare:
    def __init__(self, api_id, api_hash, redirections_file, users_file, sessions_dir, database_url=None, bot_client=None):
        self.api_id = api_id
        self.api_hash = api_hash
        self.sessions_dir = sessions_dir
        self.storage = Storage(redirections_file, users_file)
        self.clients = {}
        self.bot_client = bot_client
        self.pending_clients = {}
        self.session_storage = SessionStorage(database_url)

    async def start_client(self, phone_number):
        max_retries = 3
        retry_delay = 5
        for attempt in range(max_retries):
            try:
                if phone_number in self.clients:
                    logger.info(f"Cliente para {phone_number} já está ativo.")
                    return True
                session_string = self.session_storage.get_session(phone_number)
                logger.info(f"Recuperada sessão para {phone_number}: {'sim' if session_string else 'não'}")
                client = TelegramClient(
                    StringSession(session_string) if session_string else StringSession(),
                    self.api_id,
                    self.api_hash,
                    connection_retries=None,
                    auto_reconnect=True,
                    timeout=60
                )
                await client.connect()
                if not await client.is_user_authorized():
                    logger.info(f"Cliente {phone_number} não autorizado. Solicitando código de login.")
                    await client.send_code_request(phone_number)
                    self.pending_clients[phone_number] = client
                    return client
                else:
                    await client.start()
                session_string = client.session.save()
                save_result = self.session_storage.save_session(phone_number, session_string)
                logger.info(f"Sessão salva para {phone_number}: {'sucesso' if save_result else 'falha'}")
                await setup_message_handlers(client, self.storage)
                self.clients[phone_number] = client
                logger.info(f"Cliente iniciado e adicionado a self.clients para {phone_number}")
                return True
            except Exception as e:
                logger.error(f"Tentativa {attempt + 1}/{max_retries} falhou para {phone_number}: {e}")
                if attempt < max_retries - 1:
                    await asyncio.sleep(retry_delay)
                else:
                    logger.error(f"Não foi possível iniciar cliente para {phone_number} após {max_retries} tentativas.")
                    return False

    async def stop_client(self, phone_number):
        if phone_number in self.clients:
            try:
                session_string = self.clients[phone_number].session.save()
                save_result = self.session_storage.save_session(phone_number, session_string)
                logger.info(f"Sessão salva antes de desconectar {phone_number}: {'sucesso' if save_result else 'falha'}")
                await self.clients[phone_number].disconnect()
                logger.info(f"Cliente parado para {phone_number}")
            except Exception as e:
                logger.error(f"Erro ao parar cliente {phone_number}: {e}")
            finally:
                del self.clients[phone_number]
            return True
        logger.warning(f"Tentativa de parar cliente {phone_number}, mas não encontrado em self.clients")
        return False

    async def start_all_clients(self):
        phone_numbers = list(self.storage.redirections.keys())
        max_concurrent = 10
        for phone in phone_numbers:
            if len(self.clients) >= max_concurrent:
                logger.warning(f"Limite de {max_concurrent} clientes atingido. Ignorando {phone}.")
                continue
            if phone not in self.clients:
                result = await self.start_client(phone)
                if isinstance(result, TelegramClient):
                    self.pending_clients[phone] = result
                    logger.info(f"Cliente {phone} aguardando código de autenticação.")
                elif result:
                    logger.info(f"Cliente {phone} iniciado com sucesso em start_all_clients.")

    async def stop_all_clients(self):
        for phone in list(self.clients.keys()):
            await self.stop_client(phone)

    async def backup_all_data(self):
        try:
            for phone, client in self.clients.items():
                session_string = client.session.save()
                save_result = self.session_storage.save_session(phone, session_string)
                logger.info(f"Backup da sessão para {phone}: {'sucesso' if save_result else 'falha'}")
            self.session_storage.create_backup()
            self.session_storage.backup_redirections(self.storage.redirections)
            logger.info("Backup manual completo realizado com sucesso")
            return True
        except Exception as e:
            logger.error(f"Erro no backup manual: {e}")
            return False

    async def process_scheduled_messages(self):
        rondonia_tz = gettz("America/Porto_Velho")  # Ajustado para Rondônia (UTC-4)
        while True:
            try:
                now_utc = datetime.now(timezone.utc)
                now_rondonia = now_utc.astimezone(rondonia_tz)
                scheduled = self.session_storage.get_scheduled_messages()
                if len(scheduled) > 0:
                    logger.info(f"Recuperadas {len(scheduled)} mensagens agendadas")
                
                for msg in scheduled:
                    phone = msg["phone_number"]
                    msg_id = msg["id"]
                    
                    if phone not in self.clients:
                        logger.warning(f"Cliente para {phone} não está ativo. Pulando mensagem agendada ID {msg_id}.")
                        continue
                    client = self.clients[phone]
                    should_send = False
                    
                    # Lógica de Horário
                    if msg["schedule_type"] == "once" and msg["schedule_time"]:
                        if msg["schedule_time"].tzinfo is None:
                            schedule_time = msg["schedule_time"].replace(tzinfo=timezone.utc)
                        else:
                            schedule_time = msg["schedule_time"].astimezone(timezone.utc)
                        schedule_time_rondonia = schedule_time.astimezone(rondonia_tz)
                        time_diff = (now_utc - schedule_time).total_seconds() / 60.0
                        
                        # Debug leve para não poluir
                        # logger.debug(f"ID {msg_id} Once: diff={time_diff}")

                        if 0 <= time_diff <= 30:
                            should_send = True
                            logger.info(f"Mensagem ID {msg_id} pronta para envio (diferença: {time_diff:.2f} min).")
                        elif time_diff > 30:
                            logger.info(f"Mensagem ID {msg_id} expirada. Desativando.")
                            self.session_storage.delete_scheduled_message(msg_id)
                            continue
                    elif msg["schedule_type"] == "daily" and msg["daily_time"]:
                        if hasattr(msg["daily_time"], 'hour'):
                            current_time_rondonia = now_rondonia.time()
                            scheduled_time = msg["daily_time"]
                            now_minutes = current_time_rondonia.hour * 60 + current_time_rondonia.minute
                            scheduled_minutes = scheduled_time.hour * 60 + scheduled_time.minute
                            time_diff = now_minutes - scheduled_minutes
                            
                            last_sent = msg["last_sent"]
                            sent_today = False
                            if last_sent:
                                last_sent_rondonia = last_sent.astimezone(rondonia_tz)
                                sent_today = (now_rondonia.date() == last_sent_rondonia.date())
                            
                            if 0 <= time_diff <= 30 and not sent_today:
                                should_send = True
                                logger.info(f"Mensagem ID {msg_id} (Daily) pronta para envio.")

                    # Lógica de Envio
                    if should_send:
                        for redir_id in msg["redirection_ids"]:
                            redirection = self.storage.get_redirection(phone, redir_id)
                            if not redirection or not redirection.get("active", True):
                                continue
                            
                            for dest_id in redirection["destinations"]:
                                try:
                                    message_data = msg["message_data"]
                                    
                                    # --- ÁREA DE DEBUG DE BOTÕES ---
                                    raw_buttons = message_data.get("buttons", [])
                                    logger.info(f"DEBUG ID {msg_id}: Conteúdo bruto de 'buttons' no banco: {raw_buttons}")

                                    buttons = [
                                        Button.url(btn["text"], btn["url"])
                                        for btn in raw_buttons
                                    ]
                                    
                                    if buttons:
                                        logger.info(f"DEBUG ID {msg_id}: {len(buttons)} botões processados com sucesso.")
                                    else:
                                        logger.info(f"DEBUG ID {msg_id}: Nenhum botão foi criado (lista vazia).")
                                    # -------------------------------

                                    if message_data.get("media"):
                                        media_files = message_data["media"]
                                        
                                        # CASO 1: ÁLBUM (Várias imagens)
                                        if len(media_files) > 1:
                                            logger.info(f"DEBUG ID {msg_id}: Detectado ÁLBUM com {len(media_files)} arquivos.")
                                            
                                            # Se tiver botões, a legenda vai na mensagem de texto separada
                                            album_caption = None if buttons else message_data["text"]
                                            
                                            # 1. Envia as imagens
                                            await client.send_file(
                                                int(dest_id),
                                                file=media_files,
                                                caption=album_caption,
                                                album=True
                                            )
                                            logger.info(f"Álbum (mídias) enviado para {dest_id}")
                                            
                                            # 2. Se houver botões, envia Texto + Botões separadamente
                                            if buttons:
                                                text_content = message_data["text"] if message_data["text"] else "Confira:"
                                                logger.info(f"DEBUG ID {msg_id}: Enviando mensagem de texto separada com botões.")
                                                await client.send_message(
                                                    int(dest_id),
                                                    text_content,
                                                    buttons=buttons
                                                )
                                            else:
                                                logger.info(f"DEBUG ID {msg_id}: Sem botões, pulando envio de texto separado.")

                                        # CASO 2: IMAGEM ÚNICA
                                        else:
                                            logger.info(f"DEBUG ID {msg_id}: Detectada MÍDIA ÚNICA.")
                                            file_to_send = media_files[0]
                                            await client.send_file(
                                                int(dest_id),
                                                file=file_to_send,
                                                caption=message_data["text"],
                                                buttons=buttons if buttons else None,
                                                album=False
                                            )
                                            logger.info(f"Mídia única enviada para {dest_id} (Botões anexados: {'Sim' if buttons else 'Não'})")

                                    else:
                                        # CASO 3: APENAS TEXTO
                                        logger.info(f"DEBUG ID {msg_id}: Detectada MENSAGEM DE TEXTO.")
                                        await client.send_message(
                                            int(dest_id),
                                            message_data["text"],
                                            buttons=buttons if buttons else None
                                        )
                                        logger.info(f"Mensagem de texto enviada para {dest_id}")

                                except Exception as e:
                                    logger.error(f"Erro ao enviar mensagem agendada ID {msg_id} para {dest_id}: {e}")
                        
                        # Atualizar status pós-envio
                        if msg["schedule_type"] == "daily":
                            self.session_storage.update_last_sent(msg_id, now_utc)
                        if msg["schedule_type"] == "once":
                            self.session_storage.delete_scheduled_message(msg_id)
                            logger.info(f"Mensagem agendada ID {msg_id} desativada após envio")
            
            except Exception as e:
                logger.error(f"Erro ao processar mensagens agendadas: {e}")
            await asyncio.sleep(30)

    async def run(self):
        while True:
            try:
                await self.start_all_clients()
                asyncio.create_task(self.process_scheduled_messages())
                last_save_time = 0
                save_interval = 300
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
                                    if self.bot_client:
                                        try:
                                            # Notificação opcional
                                            pass 
                                        except Exception as e:
                                            logger.error(f"Erro ao notificar usuário: {e}")
                                    await self.stop_client(phone)
                                else:
                                    logger.info(f"Cliente {phone} reconectado com sucesso.")
                                    session_string = client.session.save()
                                    self.session_storage.save_session(phone, session_string)
                            else:
                                await client(functions.updates.GetStateRequest())
                                if should_save:
                                    session_string = client.session.save()
                                    save_result = self.session_storage.save_session(phone, session_string)
                                    logger.info(f"Salvo backup periódico da sessão para {phone}: {'sucesso' if save_result else 'falha'}")
                        except Exception as e:
                            logger.error(f"Erro ao verificar/reconectar cliente {phone}: {e}")
                    if should_save:
                        last_save_time = current_time
                    await asyncio.sleep(60)
            except Exception as e:
                logger.error(f"Erro crítico no TeleShare.run(): {e}")
            finally:
                for phone, client in list(self.clients.items()):
                    try:
                        session_string = client.session.save()
                        self.session_storage.save_session(phone, session_string)
                    except Exception as e:
                        logger.error(f"Erro ao salvar sessão final para {phone}: {e}")
                await self.stop_all_clients()
            await asyncio.sleep(10)