# teleshare.py
import logging
import asyncio
import os
import time
import re
import base64
from datetime import datetime, timezone, timedelta
from telethon import TelegramClient, functions
from telethon.sessions import StringSession
from utils.storage import Storage
from handlers.messages import setup_message_handlers
from handlers.commands import setup_command_handlers
from session_storage import SessionStorage
from dateutil.tz import gettz

# Importação das Entidades do Telethon e Funções de Checagem
from telethon.tl.types import (
    MessageEntityBold, MessageEntityItalic, MessageEntityStrike, 
    MessageEntityUnderline, MessageEntityCode, MessageEntityPre, 
    MessageEntityTextUrl, MessageEntityCustomEmoji, MessageEntityMention,
    MessageEntityUrl, MessageEntityEmail, MessageEntityBotCommand,
    MessageEntitySpoiler,
    InputPhoto, InputDocument,
    DocumentAttributeVideo, DocumentAttributeAudio
)
from telethon.tl.functions.messages import CheckChatInviteRequest
from telethon.tl.functions.contacts import ResolveUsernameRequest # Importação essencial para checagem real

logger = logging.getLogger(__name__)

# Atualizado em 02/12/2025: Correção Final - Cloud ID (Com Atributos de Vídeo e Refresh Token)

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
        # Restaura redirecionamentos do banco antes de iniciar
        logger.info("Restaurando redirecionamentos do PostgreSQL...")
        db_redirections = self.session_storage.restore_redirections()
        if db_redirections:
            self.storage.redirections = db_redirections
            # CORREÇÃO AQUI: Mudado de save_redirections() para save_data()
            self.storage.save_data()

        # Pega telefones do arquivo JSON local (que foi atualizado pelo banco) e do banco de sessões
        # para garantir que todos os clientes salvos sejam iniciados
        local_phones = list(self.storage.redirections.keys())
        
        # Busca telefones salvos no banco de dados para garantir cobertura total
        try:
            conn = self.session_storage.get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT phone_number FROM telethon_sessions")
            db_phones = [row[0] for row in cursor.fetchall()]
            conn.close()
        except Exception as e:
            logger.error(f"Erro ao buscar telefones do banco: {e}")
            db_phones = []

        # Une as listas removendo duplicatas
        phone_numbers = list(set(local_phones + db_phones))
        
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

    # --- Função Auxiliar: Contagem de caracteres compatível com Telegram (UTF-16) ---
    def len_utf16(self, text):
        return len(text.encode('utf-16-le')) // 2

    # --- Processamento com Correção Matemática de Offsets ---
    def process_text_and_entities(self, text, json_entities):
        if not text: return "", []
        
        # 1. Reconstruir entidades originais
        entities = []
        if json_entities:
            for ent in json_entities:
                try:
                    if ent['type'] == 'MessageEntityCustomEmoji':
                        entities.append(MessageEntityCustomEmoji(ent['offset'], ent['length'], int(ent['document_id'])))
                    elif ent['type'] == 'MessageEntityBold':
                        entities.append(MessageEntityBold(ent['offset'], ent['length']))
                    elif ent['type'] == 'MessageEntityItalic':
                        entities.append(MessageEntityItalic(ent['offset'], ent['length']))
                    elif ent['type'] == 'MessageEntityStrike':
                        entities.append(MessageEntityStrike(ent['offset'], ent['length']))
                    elif ent['type'] == 'MessageEntityUnderline':
                        entities.append(MessageEntityUnderline(ent['offset'], ent['length']))
                    elif ent['type'] == 'MessageEntitySpoiler':
                        entities.append(MessageEntitySpoiler(ent['offset'], ent['length']))
                    elif ent['type'] == 'MessageEntityCode':
                        entities.append(MessageEntityCode(ent['offset'], ent['length']))
                    elif ent['type'] == 'MessageEntityPre':
                        entities.append(MessageEntityPre(ent['offset'], ent['length'], ent.get('language', '')))
                    elif ent['type'] == 'MessageEntityTextUrl':
                        entities.append(MessageEntityTextUrl(ent['offset'], ent['length'], ent['url']))
                except Exception as e:
                    logger.error(f"Erro ao reconstruir entidade {ent.get('type')}: {e}")

        # 2. Substituição de Links com Cálculo UTF-16 (para botões [[texto|url]])
        pattern = r'\[\[(.*?)\|(.*?)\]\]'
        matches = list(re.finditer(pattern, text))
        
        final_text = text
        # Trabalhamos em uma cópia das entidades para não corromper durante o loop
        final_entities = list(entities)

        # Iteramos de trás para frente para manter a integridade dos índices anteriores
        for match in reversed(matches):
            start_py, end_py = match.span() # Índices Python
            
            # Textos
            match_str = text[start_py:end_py]
            display_text = match.group(1).strip()
            url = match.group(2).strip()
            if not url.startswith(('http://', 'https://')): url = 'https://' + url
            
            # Substituição no Texto
            final_text = final_text[:start_py] + display_text + final_text[end_py:]
            
            # --- CÁLCULO DE OFFSETS EM UTF-16 ---
            
            # Posição inicial do link em UTF-16 (baseado no texto ATUAL antes da troca)
            start_utf16 = self.len_utf16(final_text[:start_py])
            
            # Comprimento da tag original em UTF-16
            len_original_utf16 = self.len_utf16(match_str)
            
            # Comprimento do novo texto em UTF-16
            len_new_utf16 = self.len_utf16(display_text)
            
            # Diferença (Delta) para ajustar entidades seguintes
            diff_utf16 = len_new_utf16 - len_original_utf16
            
            # Ponto de corte em UTF-16 (onde terminava a tag original)
            end_utf16_threshold = start_utf16 + len_original_utf16

            # Ajustar entidades que estão APÓS a substituição
            for ent in final_entities:
                # Se a entidade começa depois ou exatamente onde a tag terminava
                if ent.offset >= end_utf16_threshold:
                    ent.offset += diff_utf16
                
                # Se a entidade estava DENTRO da tag (conflito), removemos para não crashar
                elif ent.offset >= start_utf16 and (ent.offset + ent.length) <= end_utf16_threshold:
                    ent.length = 0 # Marca para remoção
            
            # Criar a nova entidade de Link
            final_entities.append(MessageEntityTextUrl(start_utf16, len_new_utf16, url))

        # Limpeza final
        final_entities = [e for e in final_entities if e.length > 0]
        
        return final_text, final_entities

    # --- VERIFICAÇÃO DE LINKS (A "BALA NA AGULHA" - NOVO MÉTODO) ---
    async def verify_and_swap_links(self, client, text, entities, backups_config):
        """
        Verifica se os links originais estão ativos. Se não, troca pelo backup.
        Usa ResolveUsernameRequest para evitar cache e garantir checagem real.
        Retorna (novo_texto, novas_entidades).
        """
        if not backups_config:
            return text, entities

        new_text = text
        # Deep copy para não alterar a referência original se falhar
        import copy
        new_entities = copy.deepcopy(entities) if entities else []
        
        for original_link, backup_link in backups_config.items():
            is_active = True
            
            # Tenta verificar se o link está online
            try:
                if "t.me/+" in original_link or "joinchat" in original_link:
                    # É link de convite privado
                    if '+' in original_link:
                        hash_invite = original_link.split('+')[-1]
                    else:
                        hash_invite = original_link.split('joinchat/')[-1]
                    
                    try:
                        await client(CheckChatInviteRequest(hash_invite))
                    except (ValueError, Exception):
                        # Se der erro (InviteHashExpired, InviteHashInvalid), o link caiu
                        is_active = False
                else:
                    # É username público (ex: t.me/canal)
                    # Normalização robusta para extrair username
                    temp_link = original_link.replace("https://", "").replace("http://", "")
                    
                    if "t.me/" in temp_link:
                        username = temp_link.split("t.me/")[-1].split("/")[0]
                    elif "telegram.me/" in temp_link:
                        username = temp_link.split("telegram.me/")[-1].split("/")[0]
                    else:
                        # Tenta pegar a última parte se não tiver domínios padrão
                        username = temp_link.split("/")[-1]
                        
                    # Remove query params (?start=...)
                    username = username.split('?')[0]
                    
                    try:
                        # CORREÇÃO CRÍTICA: ResolveUsernameRequest força a checagem na API
                        # ignorando o cache local do cliente.
                        await client(ResolveUsernameRequest(username))
                    except (ValueError, Exception):
                        # Se der erro (UsernameInvalid, etc), o link caiu
                        is_active = False
            except Exception as e:
                logger.warning(f"Erro genérico ao verificar link {original_link}: {e}. Assumindo inativo por segurança.")
                is_active = False

            # Se caiu, faz a substituição (SWAP)
            if not is_active:
                logger.info(f"🚨 Link CAIU: {original_link}. Substituindo por: {backup_link}")
                
                # 1. Substitui no texto cru
                if new_text:
                    new_text = new_text.replace(original_link, backup_link)
                
                # 2. Substitui nos Hyperlinks (TextUrl)
                if new_entities:
                    for ent in new_entities:
                        # Verifica se é um TextUrl e se o URL bate com o original
                        if hasattr(ent, 'url') and ent.url == original_link:
                            ent.url = backup_link
        
        return new_text, new_entities

    async def process_scheduled_messages(self):
        # Definir Fuso Horário de Rondônia manualmente (UTC-4) para garantir estabilidade
        rondonia_tz = timezone(timedelta(hours=-4))
        
        while True:
            try:
                now_utc = datetime.now(timezone.utc)
                now_rondonia = now_utc.astimezone(rondonia_tz)
                scheduled = self.session_storage.get_scheduled_messages(active_only=True)
                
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
                            logger.info(f"Mensagem ID {msg_id} pronta para envio (once).")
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
                                # Correção Crítica: Forçar last_sent a ser UTC-aware se não for
                                if last_sent.tzinfo is None:
                                    last_sent = last_sent.replace(tzinfo=timezone.utc)
                                
                                last_sent_rondonia = last_sent.astimezone(rondonia_tz)
                                sent_today = (now_rondonia.date() == last_sent_rondonia.date())
                            
                            if 0 <= time_diff <= 30 and not sent_today:
                                should_send = True

                    if should_send:
                        # Recupera dados da mensagem
                        message_data = msg["message_data"]
                        original_text = message_data.get("text", "") or ""
                        json_entities = message_data.get("entities", [])
                        
                        # 1. Processamento Inicial (Links [[...]] + Emojis + Formatação)
                        final_text, final_entities = self.process_text_and_entities(original_text, json_entities)
                        
                        # 2. INTEGRAÇÃO DA VERIFICAÇÃO DE LINKS (BACKUP)
                        # Verifica backups antes de enviar
                        backups = message_data.get('backups', {})
                        if backups:
                            final_text, final_entities = await self.verify_and_swap_links(
                                client, final_text, final_entities, backups
                            )

                        # 3. Retrocompatibilidade com botões antigos (lista 'buttons')
                        raw_buttons = message_data.get("buttons", [])
                        if raw_buttons:
                            for btn in raw_buttons:
                                btn_text = f"\n\n🔗 {btn['text']}"
                                start_pos_utf16 = self.len_utf16(final_text)
                                final_text += btn_text
                                link_len_utf16 = self.len_utf16(f"🔗 {btn['text']}") - self.len_utf16("🔗 ")
                                actual_link_start = start_pos_utf16 + self.len_utf16("\n\n🔗 ")
                                final_entities.append(MessageEntityTextUrl(actual_link_start, self.len_utf16(btn['text']), btn['url']))

                        for redir_id in msg["redirection_ids"]:
                            redirection = self.storage.get_redirection(phone, redir_id)
                            if not redirection or not redirection.get("active", True):
                                continue
                            
                            for dest_id in redirection["destinations"]:
                                try:
                                    # 4. Envio (SEM parse_mode='md')
                                    if message_data.get("media"):
                                        media_list = message_data["media"]
                                        files_to_send = []
                                        
                                        # Processar cada item da lista de mídia
                                        for item in media_list:
                                            # Nova Lógica: Tentar buscar a mensagem original (Refresh Token)
                                            file_to_send_item = None
                                            
                                            # Se tivermos as coordenadas da mensagem original salvas
                                            if isinstance(item, dict) and item.get("saved_source_chat") and item.get("saved_source_id"):
                                                try:
                                                    # Busca a mensagem fresca direto do Telegram
                                                    fresh_msg = await client.get_messages(
                                                        int(item["saved_source_chat"]), 
                                                        ids=int(item["saved_source_id"])
                                                    )
                                                    if fresh_msg and fresh_msg.media:
                                                        file_to_send_item = fresh_msg.media
                                                        logger.info(f"Mídia recuperada com token fresco da fonte: {item['saved_source_id']}")
                                                except Exception as e_fetch:
                                                    logger.error(f"Falha ao buscar mídia original para refresh: {e_fetch}")

                                            # Se não conseguiu buscar a fresca (ou não tem source salvo), tenta usar o JSON antigo (Backup/Legacy)
                                            if not file_to_send_item and isinstance(item, dict) and item.get("type") == "cloud_ref":
                                                try:
                                                    file_ref = base64.b64decode(item["file_reference"])
                                                    
                                                    # RECONSTRUÇÃO DOS ATRIBUTOS
                                                    attributes = []
                                                    for attr in item.get("attributes", []):
                                                        if attr["type"] == "video":
                                                            attributes.append(DocumentAttributeVideo(
                                                                duration=attr["duration"],
                                                                w=attr["w"],
                                                                h=attr["h"],
                                                                round_message=attr["round_message"],
                                                                supports_streaming=attr["supports_streaming"]
                                                            ))
                                                        elif attr["type"] == "audio":
                                                            attributes.append(DocumentAttributeAudio(
                                                                duration=attr["duration"],
                                                                title=attr.get("title"),
                                                                performer=attr.get("performer")
                                                            ))

                                                    if item["media_type"] == "photo":
                                                        file_to_send_item = InputPhoto(
                                                            id=item["id"],
                                                            access_hash=item["access_hash"],
                                                            file_reference=file_ref
                                                        )
                                                    elif item["media_type"] == "document":
                                                        file_to_send_item = InputDocument(
                                                            id=item["id"],
                                                            access_hash=item["access_hash"],
                                                            file_reference=file_ref
                                                        )
                                                except Exception as e:
                                                    logger.error(f"Erro ao reconstruir Cloud Media antigo: {e}")
                                            
                                            # Lógica para arquivos locais
                                            elif isinstance(item, str):
                                                if os.path.exists(item):
                                                    file_to_send_item = item
                                                else:
                                                    logger.warning(f"Arquivo local não encontrado: {item}")

                                            if file_to_send_item:
                                                files_to_send.append(file_to_send_item)

                                        if not files_to_send:
                                            logger.error(f"Nenhuma mídia válida encontrada para envio no ID {msg_id}")
                                            continue # Pula se não tiver mídia válida

                                        file_to_send = files_to_send if len(files_to_send) > 1 else files_to_send[0]
                                        
                                        # Passa os atributos se for vídeo único e usando método antigo
                                        send_kwargs = {
                                            "file": file_to_send,
                                            "caption": final_text,
                                            "formatting_entities": final_entities,
                                            "force_document": False,
                                            "parse_mode": None
                                        }
                                        
                                        if len(files_to_send) == 1 and isinstance(file_to_send, (InputDocument, InputPhoto)) and 'attributes' in locals() and attributes:
                                            send_kwargs["attributes"] = attributes

                                        await client.send_file(int(dest_id), **send_kwargs)
                                        logger.info(f"Mídia(s) com entidades enviada(s) para {dest_id}")
                                    else:
                                        await client.send_message(
                                            int(dest_id),
                                            final_text,
                                            formatting_entities=final_entities, # Entidades Manuais
                                            link_preview=True,
                                            parse_mode=None
                                        )
                                        logger.info(f"Texto com entidades enviado para {dest_id}")

                                except Exception as e:
                                    logger.error(f"Erro ao enviar ID {msg_id} para {dest_id}: {e}")
                        
                        if msg["schedule_type"] == "daily":
                            self.session_storage.update_last_sent(msg_id, now_utc)
                            logger.info(f"Atualizado last_sent para mensagem diária ID {msg_id}")
                        if msg["schedule_type"] == "once":
                            self.session_storage.delete_scheduled_message(msg_id)
                            logger.info(f"Mensagem ID {msg_id} desativada após envio")
            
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