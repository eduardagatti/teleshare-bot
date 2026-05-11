# teleshare.py
import logging
import asyncio
import os
import time
import re
import base64
import json
from datetime import datetime, timezone, timedelta
from telethon import TelegramClient, functions, Button
from telethon.sessions import StringSession
from telethon.errors import AuthKeyDuplicatedError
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
                
                # --- CORREÇÃO AQUI: Define is_bot=False para clientes de usuário ---
                await setup_message_handlers(client, self.storage, is_bot=False)
                
                self.clients[phone_number] = client
                logger.info(f"Cliente iniciado e adicionado a self.clients para {phone_number}")
                return True
            except AuthKeyDuplicatedError:
                logger.warning(f"Sessão duplicada detectada para {phone_number}. Apagando sessão e tentando com sessão limpa.")
                self.session_storage.delete_session(phone_number)
                # Força nova tentativa imediata com StringSession vazia
                continue
            except Exception as e:
                logger.error(f"Tentativa {attempt + 1}/{max_retries} falhou para {phone_number}: {e}")
                if attempt < max_retries - 1:
                    await asyncio.sleep(retry_delay)
                else:
                    logger.error(f"Não foi possível iniciar cliente para {phone_number} após {max_retries} tentativas.")
                    return e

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
            # CORREÇÃO: Usa save_data() em vez de save_redirections()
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

        # No startup, só reconecta números que têm sessão salva no banco
        # Números sem sessão precisam de reconexão manual pelo bot
        phone_numbers = list(set(db_phones))

        max_concurrent = 10
        for phone in phone_numbers:
            if len(self.clients) >= max_concurrent:
                logger.warning(f"Limite de {max_concurrent} clientes atingido. Ignorando {phone}.")
                continue
            if phone not in self.clients:
                result = await self.start_client(phone)
                if isinstance(result, TelegramClient):
                    # Sessão expirou — não envia código automaticamente, aguarda reconexão manual
                    await result.disconnect()
                    logger.warning(f"Sessão expirada para {phone}. Reconexão manual necessária.")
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

    # --- Função Auxiliar: Serializar Entidades para salvar no JSON do Banco ---
    def serialize_entities(self, entities):
        """Converte objetos MessageEntity do Telethon de volta para lista de dicionários JSON."""
        json_entities = []
        for ent in entities:
            data = {'offset': ent.offset, 'length': ent.length}
            if isinstance(ent, MessageEntityBold): data['type'] = 'MessageEntityBold'
            elif isinstance(ent, MessageEntityItalic): data['type'] = 'MessageEntityItalic'
            elif isinstance(ent, MessageEntityStrike): data['type'] = 'MessageEntityStrike'
            elif isinstance(ent, MessageEntityUnderline): data['type'] = 'MessageEntityUnderline'
            elif isinstance(ent, MessageEntityCode): data['type'] = 'MessageEntityCode'
            elif isinstance(ent, MessageEntitySpoiler): data['type'] = 'MessageEntitySpoiler'
            elif isinstance(ent, MessageEntityPre): 
                data['type'] = 'MessageEntityPre'
                data['language'] = ent.language
            elif isinstance(ent, MessageEntityTextUrl): 
                data['type'] = 'MessageEntityTextUrl'
                data['url'] = ent.url
            elif isinstance(ent, MessageEntityCustomEmoji): 
                data['type'] = 'MessageEntityCustomEmoji'
                data['document_id'] = ent.document_id
            json_entities.append(data)
        return json_entities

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

    # --- VERIFICAÇÃO DE LINKS (A "BALA NA AGULHA" - CORRIGIDO) ---
    async def verify_and_swap_links(self, client, text, entities, backups_config, buttons=None):
        """
        Verifica se os links originais estão ativos. Se não, troca pelo backup.
        Usa ResolveUsernameRequest para evitar cache e garantir checagem real.
        Retorna (novo_texto, novas_entidades, novos_botoes, lista_trocas).
        """
        if not backups_config:
            return text, entities, buttons, []

        new_text = text
        import copy
        new_entities = copy.deepcopy(entities) if entities else []
        new_buttons = copy.deepcopy(buttons) if buttons else []
        swaps_occurred = [] # Lista de dicionários {'original': '...', 'new': '...'}
        
        for original_link, backup_link in backups_config.items():
            is_active = True
            
            try:
                # Normalização: Remove protocolo e espaços para análise
                clean_link = original_link.replace("https://", "").replace("http://", "").strip()
                
                if "joinchat" in clean_link or clean_link.startswith("t.me/+"):
                    # É link de convite privado
                    if '+' in clean_link:
                        hash_invite = clean_link.split('+')[-1]
                    else:
                        hash_invite = clean_link.split('joinchat/')[-1]
                    
                    try:
                        await client(CheckChatInviteRequest(hash_invite))
                    except (ValueError, Exception):
                        # Se der erro (InviteHashExpired, InviteHashInvalid), o link caiu
                        is_active = False
                else:
                    # É username público (ex: t.me/canal, telegram.me/bot, @usuario)
                    # Extrai apenas o username, ignorando o resto
                    if "t.me/" in clean_link:
                        parts = clean_link.split("t.me/")
                        username = parts[-1].split("/")[0]
                    elif "telegram.me/" in clean_link:
                        parts = clean_link.split("telegram.me/")
                        username = parts[-1].split("/")[0]
                    else:
                        # Tenta pegar a primeira parte se não tiver domínio explícito
                        parts = [clean_link] # Fallback
                        username = clean_link.split("/")[0]

                    # Remove query params (?start=...)
                    username = username.split('?')[0]
                    
                    # --- CORREÇÃO IMPORTANTE AQUI ---
                    # Remove o @ se estiver presente, pois a API ResolveUsernameRequest rejeita @
                    if username.startswith('@'):
                        username = username[1:]
                    # --------------------------------
                    
                    try:
                        # ResolveUsernameRequest força a checagem na API
                        # Evita checar caminhos complexos que não são usernames
                        if '/' not in username and username:
                            await client(ResolveUsernameRequest(username))
                    except (ValueError, Exception) as e:
                        logger.warning(f"Link {original_link} (user: {username}) falhou na checagem: {e}")
                        is_active = False
                        
            except Exception as e:
                logger.warning(f"Erro genérico ao verificar link {original_link}: {e}. Assumindo inativo.")
                is_active = False

            if not is_active:
                logger.info(f"🚨 Link CAIU: {original_link}. Substituindo por: {backup_link}")
                swaps_occurred.append({'original': original_link, 'new': backup_link})
                
                simple_link = original_link.replace("https://", "").replace("http://", "")
                
                # 1. Substitui no texto cru
                if new_text:
                    # Tenta substituir o link COMPLETO (ex: https://t.me/...)
                    new_text = new_text.replace(original_link, backup_link)
                    
                    # Tenta substituir TAMBÉM a versão sem protocolo (ex: t.me/...)
                    new_text = new_text.replace(simple_link, backup_link)
                
                # 2. Substitui nos Hyperlinks (TextUrl)
                if new_entities:
                    for ent in new_entities:
                        if hasattr(ent, 'url') and (ent.url == original_link or ent.url == simple_link):
                            ent.url = backup_link

                # 3. Substitui nos Botões (Url Buttons)
                if new_buttons:
                    for btn in new_buttons:
                        if 'url' in btn and (btn['url'] == original_link or btn['url'] == simple_link):
                            btn['url'] = backup_link
        
        return new_text, new_entities, new_buttons, swaps_occurred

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
                                if last_sent.tzinfo is None:
                                    last_sent = last_sent.replace(tzinfo=timezone.utc)
                                last_sent_rondonia = last_sent.astimezone(rondonia_tz)
                                sent_today = (now_rondonia.date() == last_sent_rondonia.date())
                            
                            if 0 <= time_diff <= 30 and not sent_today:
                                should_send = True

                    if should_send:
                        message_data = msg["message_data"]
                        original_text = message_data.get("text", "") or ""
                        json_entities = message_data.get("entities", [])
                        raw_buttons = message_data.get("buttons", [])
                        
                        # Processa entidades básicas
                        final_text, final_entities = self.process_text_and_entities(original_text, json_entities)
                        
                        # INTEGRAÇÃO DA VERIFICAÇÃO DE LINKS COM UPDATE PERMANENTE
                        backups = message_data.get('backups', {})
                        swaps_report = []
                        
                        if backups:
                            final_text, final_entities, raw_buttons, swaps = await self.verify_and_swap_links(
                                client, final_text, final_entities, backups, raw_buttons
                            )
                            
                            if swaps:
                                logger.info(f"Link Swaps realizados na msg {msg_id}: {swaps}")
                                swaps_report = swaps
                                
                                # 1. Atualizar a mensagem ATUAL permanentemente
                                message_data['text'] = final_text
                                message_data['buttons'] = raw_buttons
                                # Serializa as entidades atualizadas de volta para JSON
                                message_data['entities'] = self.serialize_entities(final_entities)
                                
                                # Remove o backup usado (pois agora ele é o oficial)
                                for swap in swaps:
                                    if swap['original'] in message_data['backups']:
                                        del message_data['backups'][swap['original']]
                                
                                self.session_storage.update_scheduled_message_data(msg_id, message_data)
                                
                                # 2. Batch Update: Atualizar TODAS outras mensagens com o mesmo link
                                all_msgs = self.session_storage.get_scheduled_messages(phone, active_only=True)
                                count_updated = 0
                                
                                for other_msg in all_msgs:
                                    if other_msg['id'] == msg_id: continue # Já atualizada
                                    
                                    o_data = other_msg['message_data']
                                    o_text = o_data.get('text', '')
                                    o_ents = o_data.get('entities', [])
                                    o_btns = o_data.get('buttons', [])
                                    o_backups = o_data.get('backups', {})
                                    
                                    changed = False
                                    
                                    # Processa objetos temporariamente para troca fácil
                                    _, temp_ents = self.process_text_and_entities(o_text, o_ents)
                                    
                                    for swap in swaps:
                                        orig = swap['original']
                                        new_l = swap['new']
                                        simple_orig = orig.replace("https://", "").replace("http://", "")
                                        
                                        # Troca Texto
                                        if orig in o_text or simple_orig in o_text:
                                            o_text = o_text.replace(orig, new_l).replace(simple_orig, new_l)
                                            changed = True
                                            
                                        # Troca Entidades
                                        for e in temp_ents:
                                            if hasattr(e, 'url') and (e.url == orig or e.url == simple_orig):
                                                e.url = new_l
                                                changed = True
                                        
                                        # Troca Botões
                                        if o_btns:
                                            for b in o_btns:
                                                if b.get('url') == orig or b.get('url') == simple_orig:
                                                    b['url'] = new_l
                                                    changed = True
                                        
                                        # Remove Backup da outra mensagem também
                                        if orig in o_backups:
                                            del o_backups[orig]
                                            changed = True

                                    if changed:
                                        o_data['text'] = o_text
                                        o_data['entities'] = self.serialize_entities(temp_ents)
                                        o_data['buttons'] = o_btns
                                        o_data['backups'] = o_backups
                                        self.session_storage.update_scheduled_message_data(other_msg['id'], o_data)
                                        count_updated += 1

                                # 3. Notificar Usuário (Agora com Botão de Ação)
                                try:
                                    report_txt = (
                                        f"⚠️ **Aviso de Link Expirado - TeleShare**\n\n"
                                        f"O sistema identificou que links expiraram na mensagem agendada **ID {msg_id}** e realizou a substituição automática.\n\n"
                                    )
                                    for s in swaps:
                                        report_txt += f"❌ **Expirado:** `{s['original']}`\n✅ **Novo Link (Definido como Oficial):** `{s['new']}`\n\n"
                                    
                                    report_txt += f"🔄 O link reserva tornou-se o link principal permanentemente. **Por favor, cadastre um novo link reserva para segurança.**\n"
                                    
                                    if count_updated > 0:
                                        report_txt += f"\n📦 **Atualização em Lote:** Encontrei e atualizei este mesmo link em outras **{count_updated}** mensagens agendadas automaticamente."
                                    
                                    # NOVA LÓGICA: Envia pelo Bot com Botão se possível
                                    if self.bot_client:
                                        me = await client.get_me()
                                        # Cria o botão com callback data para o bot identificar
                                        action_button = Button.inline("🔗 Cadastrar Novo Reserva", data=f"newbkp:{msg_id}")
                                        
                                        await self.bot_client.send_message(me.id, report_txt, buttons=action_button)
                                        logger.info(f"Notificação enviada via BOT para {me.id}")
                                    else:
                                        # Fallback para Mensagens Salvas (como antes)
                                        await client.send_message('me', report_txt)
                                        
                                except Exception as e_notify:
                                    logger.error(f"Erro ao notificar usuário sobre troca de link: {e_notify}")

                        # Prepara envio (reconstrução final de texto com botões concatenados para texto normal)
                        # Nota: Se o layout for botões inline, o tratamento seria outro, mas aqui seguimos o padrão de concatenar links no final.
                        final_text_for_send = final_text
                        final_entities_for_send = list(final_entities)
                        
                        if raw_buttons:
                            for btn in raw_buttons:
                                btn_text = f"\n\n🔗 {btn['text']}"
                                start_pos_utf16 = self.len_utf16(final_text_for_send)
                                final_text_for_send += btn_text
                                # link_len_utf16 = self.len_utf16(f"🔗 {btn['text']}") - self.len_utf16("🔗 ")
                                actual_link_start = start_pos_utf16 + self.len_utf16("\n\n🔗 ")
                                final_entities_for_send.append(MessageEntityTextUrl(actual_link_start, self.len_utf16(btn['text']), btn['url']))

                        for redir_id in msg["redirection_ids"]:
                            redirection = self.storage.get_redirection(phone, redir_id)
                            if not redirection or not redirection.get("active", True):
                                continue
                            
                            for dest_id in redirection["destinations"]:
                                try:
                                    if message_data.get("media"):
                                        media_list = message_data["media"]
                                        files_to_send = []
                                        
                                        for item in media_list:
                                            file_to_send_item = None
                                            if isinstance(item, dict) and item.get("saved_source_chat") and item.get("saved_source_id"):
                                                try:
                                                    fresh_msg = await client.get_messages(
                                                        int(item["saved_source_chat"]), 
                                                        ids=int(item["saved_source_id"])
                                                    )
                                                    if fresh_msg and fresh_msg.media:
                                                        file_to_send_item = fresh_msg.media
                                                        logger.info(f"Mídia recuperada com token fresco da fonte: {item['saved_source_id']}")
                                                except Exception as e_fetch:
                                                    logger.error(f"Falha ao buscar mídia original para refresh: {e_fetch}")

                                            if not file_to_send_item and isinstance(item, dict) and item.get("type") == "cloud_ref":
                                                try:
                                                    file_ref = base64.b64decode(item["file_reference"])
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
                                            
                                            elif isinstance(item, str):
                                                if os.path.exists(item):
                                                    file_to_send_item = item
                                                else:
                                                    logger.warning(f"Arquivo local não encontrado: {item}")

                                            if file_to_send_item:
                                                files_to_send.append(file_to_send_item)

                                        if not files_to_send:
                                            logger.error(f"Nenhuma mídia válida encontrada para envio no ID {msg_id}")
                                            continue 

                                        file_to_send = files_to_send if len(files_to_send) > 1 else files_to_send[0]
                                        
                                        send_kwargs = {
                                            "file": file_to_send,
                                            "caption": final_text_for_send,
                                            "formatting_entities": final_entities_for_send,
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
                                            final_text_for_send,
                                            formatting_entities=final_entities_for_send, 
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
                # --- CORREÇÃO AQUI: INICIA HANDLERS DO BOT ---
                if self.bot_client:
                    await setup_message_handlers(self.bot_client, self.storage, is_bot=True)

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