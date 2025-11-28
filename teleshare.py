#teleshare.py
import logging
import asyncio
import os
import time
import re
from datetime import datetime, timezone, timedelta
from telethon import TelegramClient, functions
from telethon.sessions import StringSession
from utils.storage import Storage
from handlers.messages import setup_message_handlers
from handlers.commands import setup_command_handlers
from session_storage import SessionStorage
from dateutil.tz import gettz
from telethon.tl.types import (
    MessageEntityBold, MessageEntityItalic, MessageEntityStrike, 
    MessageEntityUnderline, MessageEntityCode, MessageEntityPre, 
    MessageEntityTextUrl, MessageEntityCustomEmoji
)

logger = logging.getLogger(__name__)

# Atualizado em 28/11/2025: Suporte Completo a Emojis Premium + Links Inline [[Texto|Url]]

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

    # --- Função Mágica: Reconstrói Entidades e Ajusta Offsets ---
    def reconstruct_entities_with_links(self, text, json_entities):
        """
        Processa o texto procurando por [[texto|link]], substitui por texto limpo,
        cria entidades de link e AJUSTA os offsets das entidades originais (emojis).
        """
        if not text: return "", []
        
        # 1. Deserializar entidades salvas no banco
        original_entities = []
        if json_entities:
            for ent in json_entities:
                # Reconstrói o objeto Telethon correto
                if ent['type'] == 'MessageEntityCustomEmoji':
                    original_entities.append(MessageEntityCustomEmoji(ent['offset'], ent['length'], ent['document_id']))
                elif ent['type'] == 'MessageEntityBold':
                    original_entities.append(MessageEntityBold(ent['offset'], ent['length']))
                elif ent['type'] == 'MessageEntityItalic':
                    original_entities.append(MessageEntityItalic(ent['offset'], ent['length']))
                elif ent['type'] == 'MessageEntityStrike':
                    original_entities.append(MessageEntityStrike(ent['offset'], ent['length']))
                elif ent['type'] == 'MessageEntityUnderline':
                    original_entities.append(MessageEntityUnderline(ent['offset'], ent['length']))
                elif ent['type'] == 'MessageEntityCode':
                    original_entities.append(MessageEntityCode(ent['offset'], ent['length']))
                elif ent['type'] == 'MessageEntityPre':
                    original_entities.append(MessageEntityPre(ent['offset'], ent['length'], ent.get('language', '')))
                elif ent['type'] == 'MessageEntityTextUrl':
                    original_entities.append(MessageEntityTextUrl(ent['offset'], ent['length'], ent['url']))
        
        # 2. Encontrar e processar tags [[texto|link]]
        # Regex para [[ Texto | URL ]]
        pattern = r'\[\[(.*?)\|(.*?)\]\]'
        
        final_text = ""
        final_entities = []
        last_pos = 0
        accumulated_offset_diff = 0 # O quanto o texto encolheu ou esticou

        # Iteramos sobre os links encontrados
        for match in re.finditer(pattern, text):
            start_match, end_match = match.span()
            
            # Texto antes do link
            segment_before = text[last_pos:start_match]
            final_text += segment_before
            
            # Dados do link
            display_text = match.group(1).strip()
            url = match.group(2).strip()
            if not url.startswith(('http://', 'https://')):
                url = 'https://' + url
            
            # Cria a entidade de link
            link_offset = len(final_text)
            link_length = len(display_text)
            final_entities.append(MessageEntityTextUrl(link_offset, link_length, url))
            
            # Adiciona o texto do link ao final
            final_text += display_text
            
            # Calcula o deslocamento
            original_length = end_match - start_match
            new_length = len(display_text)
            diff = new_length - original_length
            
            # Processa entidades originais que estavam ANTES ou DURANTE este trecho
            # (Simplificação: assume que tags não quebram emojis ao meio)
            
            last_pos = end_match
            accumulated_offset_diff += diff

        # Adiciona o resto do texto
        final_text += text[last_pos:]

        # 3. Reajustar as entidades originais (Emojis, etc)
        # Precisamos recalcular a posição delas com base no novo texto
        # Esta é uma aproximação. Se houver muitos links antes do emoji, o offset muda.
        
        # Maneira robusta: Recriar o texto e mapear índices antigos -> novos é complexo.
        # Abordagem simplificada eficaz: recalcular baseando-se na diferença acumulada.
        
        # Reiniciar para fazer direito: vamos iterar e construir tudo junto?
        # Melhor: Fazer a substituição e usar um 'offset_map'
        
        # -- REINÍCIO DA LÓGICA DE SUBSTITUIÇÃO + AJUSTE --
        # Vamos reconstruir o texto e ajustar entidades em uma única passada se possível.
        # Mas como entidades podem estar em qualquer lugar, vamos usar a lógica de "shift".
        
        final_text_v2 = text
        entities_v2 = list(original_entities) # Copia
        
        # Encontrar todos os links (Reverse order para não quebrar offsets enquanto substituímos)
        matches = list(re.finditer(pattern, text))
        
        # Iteramos de trás para frente para substituir o texto sem estragar os índices dos links anteriores
        for match in reversed(matches):
            start, end = match.span()
            display_text = match.group(1).strip()
            url = match.group(2).strip()
            if not url.startswith(('http://', 'https://')): url = 'https://' + url
            
            # Substituir no texto
            prefix = final_text_v2[:start]
            suffix = final_text_v2[end:]
            final_text_v2 = prefix + display_text + suffix
            
            # Adicionar a entidade do link
            # O offset do link é 'start'
            entities_v2.append(MessageEntityTextUrl(start, len(display_text), url))
            
            # Calcular a diferença de tamanho
            diff = len(display_text) - (end - start)
            
            # AJUSTAR TODAS AS ENTIDADES QUE ESTÃO APÓS ESTE PONTO
            for ent in entities_v2:
                if ent.offset >= end:
                    ent.offset += diff
                    
            # Se alguma entidade estava "dentro" do que foi substituído, removemos (ex: bold dentro do link tag)
            # (Simplificação: removemos entidades que colidem com a tag substituída para evitar erro)
            entities_v2 = [e for e in entities_v2 if not (e.offset >= start and e.offset < end)]

        return final_text_v2, entities_v2

    async def process_scheduled_messages(self):
        rondonia_tz = gettz("America/Porto_Velho")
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
                        logger.warning(f"Cliente para {phone} não está ativo.")
                        continue
                    client = self.clients[phone]
                    should_send = False
                    
                    if msg["schedule_type"] == "once" and msg["schedule_time"]:
                        if msg["schedule_time"].tzinfo is None:
                            schedule_time = msg["schedule_time"].replace(tzinfo=timezone.utc)
                        else:
                            schedule_time = msg["schedule_time"].astimezone(timezone.utc)
                        time_diff = (now_utc - schedule_time).total_seconds() / 60.0
                        if 0 <= time_diff <= 30:
                            should_send = True
                        elif time_diff > 30:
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

                    if should_send:
                        for redir_id in msg["redirection_ids"]:
                            redirection = self.storage.get_redirection(phone, redir_id)
                            if not redirection or not redirection.get("active", True):
                                continue
                            
                            for dest_id in redirection["destinations"]:
                                try:
                                    message_data = msg["message_data"]
                                    original_text = message_data.get("text", "") or ""
                                    json_entities = message_data.get("entities", [])
                                    
                                    # PROCESSAMENTO MÁGICO
                                    final_text, final_entities = self.reconstruct_entities_with_links(original_text, json_entities)
                                    
                                    # Adiciona botões antigos como links no final (retrocompatibilidade)
                                    raw_buttons = message_data.get("buttons", [])
                                    if raw_buttons:
                                        base_offset = len(final_text)
                                        for btn in raw_buttons:
                                            final_text += "\n\n🔗 " + btn['text']
                                            # Cria entidade de link para o texto adicionado
                                            link_len = len(btn['text'])
                                            # Offset é atual len - len do texto - len do emoji
                                            start_pos = len(final_text) - link_len
                                            final_entities.append(MessageEntityTextUrl(start_pos, link_len, btn['url']))

                                    if message_data.get("media"):
                                        media_files = message_data["media"]
                                        file_to_send = media_files if len(media_files) > 1 else media_files[0]
                                        
                                        await client.send_file(
                                            int(dest_id),
                                            file=file_to_send,
                                            caption=final_text,
                                            formatting_entities=final_entities, # Entidades reais (Premium + Links)
                                            force_document=False
                                        )
                                        logger.info(f"Mídia(s) com entidades enviada(s) para {dest_id}")
                                    else:
                                        await client.send_message(
                                            int(dest_id),
                                            final_text,
                                            formatting_entities=final_entities, # Entidades reais
                                            link_preview=True
                                        )
                                        logger.info(f"Texto com entidades enviado para {dest_id}")

                                except Exception as e:
                                    logger.error(f"Erro ao enviar ID {msg_id} para {dest_id}: {e}")
                        
                        if msg["schedule_type"] == "daily":
                            self.session_storage.update_last_sent(msg_id, now_utc)
                        if msg["schedule_type"] == "once":
                            self.session_storage.delete_scheduled_message(msg_id)
            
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
                                await client.connect()
                                if not await client.is_user_authorized():
                                    await self.stop_client(phone)
                                else:
                                    session_string = client.session.save()
                                    self.session_storage.save_session(phone, session_string)
                            else:
                                await client(functions.updates.GetStateRequest())
                                if should_save:
                                    session_string = client.session.save()
                                    self.session_storage.save_session(phone, session_string)
                                    logger.info(f"Salvo backup periódico da sessão para {phone}")
                        except Exception as e:
                            logger.error(f"Erro ao verificar/reconectar cliente {phone}: {e}")
                    if should_save:
                        last_save_time = current_time
                    await asyncio.sleep(60)
            except Exception as e:
                logger.error(f"Erro crítico no TeleShare.run(): {e}")
            finally:
                await self.stop_all_clients()
            await asyncio.sleep(10)