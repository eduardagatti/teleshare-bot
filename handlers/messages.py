# handlers/messages.py
import logging
import asyncio
import copy
import re
from collections import defaultdict
from io import BytesIO

from telethon import events
from telethon.errors import (
    ChannelPrivateError, ChatWriteForbiddenError, UserBannedInChannelError,
    ChannelBannedError, ChatAdminRequiredError, UserNotParticipantError,
    UserIsBlockedError,
)
from PIL import Image, ImageDraw, ImageFont

from utils.filters import should_filter_message, filter_by_keyword
from handlers.commands import user_states, get_main_menu # Importação crucial para os estados

# Importação das Entidades
from telethon.tl.types import (
    MessageEntityBold, MessageEntityItalic, MessageEntityStrike,
    MessageEntityUnderline, MessageEntityCode, MessageEntityPre,
    MessageEntityTextUrl, MessageEntityCustomEmoji, MessageEntityMention,
    MessageEntityUrl, MessageEntityEmail, MessageEntityBotCommand,
    MessageEntitySpoiler, MessageMediaWebPage, MessageMediaUnsupported
)

logger = logging.getLogger(__name__)

redirected_messages = {}
albums_pending = defaultdict(list)

# Erros que indicam que o canal/grupo destino ficou inacessível
CHANNEL_INACTIVE_ERRORS = (
    ChannelPrivateError, ChatWriteForbiddenError, UserBannedInChannelError,
    ChannelBannedError, ChatAdminRequiredError, UserNotParticipantError,
    UserIsBlockedError,
)

# Evita notificações duplicadas na mesma sessão
_notified_inactive: set = set()


async def _handle_inactive_destination(client, bot_client, storage, phone, redir_id, dest_id, error):
    """Remove um destino inacessível do repasse e notifica o dono via bot."""
    key = (phone, redir_id, dest_id)
    if key in _notified_inactive:
        return
    _notified_inactive.add(key)

    config = storage.get_redirection(phone, redir_id)
    if not config:
        return

    new_dests = [d for d in config["destinations"] if d != dest_id]
    storage.update_redirection_channels(phone, redir_id, config["sources"], new_dests)
    logger.warning(f"Canal destino {dest_id} removido do repasse '{redir_id}' ({phone}): {error}")

    try:
        me = await client.get_me()
        msg = (
            f"⚠️ **Canal removido automaticamente**\n\n"
            f"O canal/grupo `{dest_id}` do repasse **{redir_id}** ficou inacessível "
            f"e foi removido da lista de destinos.\n\n"
            f"**Motivo:** `{type(error).__name__}`"
        )
        if bot_client:
            await bot_client.send_message(me.id, msg)
        else:
            await client.send_message("me", msg)
    except Exception as e:
        logger.error(f"Erro ao notificar remoção de canal inativo: {e}")


def has_premium_features(message):
    """Verifica se a mensagem tem emojis premium"""
    if hasattr(message, 'entities') and message.entities:
        for entity in message.entities:
            if isinstance(entity, MessageEntityCustomEmoji):
                return True
    return False


def len_utf16(text):
    """Contagem de caracteres compatível com Telegram (UTF-16)"""
    if not text:
        return 0
    return len(text.encode('utf-16-le')) // 2


def parse_markdown_manually(text):
    """
    Processa Markdown simples (Bold, Italic, Link) manualmente.
    """
    if not text:
        return "", []

    final_text = text
    entities = []

    patterns = [
        (r'\[(.*?)\]\((.*?)\)', MessageEntityTextUrl),
        (r'\*\*(.*?)\*\*', MessageEntityBold),
        (r'__(.*?)__', MessageEntityItalic),
        (r'`(.*?)`', MessageEntityCode),
    ]

    for pattern_re, EntityClass in patterns:
        matches = list(re.finditer(pattern_re, final_text))
        
        for match in reversed(matches):
            start_py, end_py = match.span()
            full_match_str = match.group(0)
            
            if EntityClass == MessageEntityTextUrl:
                display_text = match.group(1)
                url = match.group(2)
                ent_len_utf16 = len_utf16(display_text)
                entity = MessageEntityTextUrl(0, ent_len_utf16, url)
            else:
                display_text = match.group(1)
                ent_len_utf16 = len_utf16(display_text)
                entity = EntityClass(0, ent_len_utf16)

            start_utf16 = len_utf16(final_text[:start_py])
            entity.offset = start_utf16
            
            len_original_utf16 = len_utf16(full_match_str)
            len_new_utf16 = len_utf16(display_text)
            diff_utf16 = len_new_utf16 - len_original_utf16
            end_utf16_threshold = start_utf16 + len_original_utf16

            final_text = final_text[:start_py] + display_text + final_text[end_py:]
            entities.append(entity)

            for ent in entities:
                if ent is entity:
                    continue
                if ent.offset >= end_utf16_threshold:
                    ent.offset += diff_utf16
                elif ent.offset >= start_utf16 and (ent.offset + ent.length) <= end_utf16_threshold:
                    ent.length = 0

    entities = [e for e in entities if e.length > 0]
    return final_text, entities


def apply_custom_links(text: str, entities: list):
    """Processa [[Texto|url]] → texto clicável com ajuste perfeito de offsets"""
    if not text:
        return text, entities

    final_text = text
    final_entities = copy.deepcopy(entities) if entities else []

    pattern = r'\[\[(.*?)\|(.*?)\]\]'
    matches = list(re.finditer(pattern, final_text))

    for match in reversed(matches):
        start_py, end_py = match.span()
        display_text = match.group(1).strip()
        url = match.group(2).strip()
        if not url.startswith(('http://', 'https://')):
            url = 'https://' + url

        match_str = match.group(0)
        len_original_utf16 = len_utf16(match_str)
        len_new_utf16 = len_utf16(display_text)
        diff_utf16 = len_new_utf16 - len_original_utf16

        start_utf16 = len_utf16(final_text[:start_py])
        end_utf16_threshold = start_utf16 + len_original_utf16

        for ent in final_entities:
            if ent.offset >= end_utf16_threshold:
                ent.offset += diff_utf16
            elif ent.offset >= start_utf16 and (ent.offset + ent.length) <= end_utf16_threshold:
                ent.length = 0

        final_text = final_text[:start_py] + display_text + final_text[end_py:]
        final_entities.append(MessageEntityTextUrl(start_utf16, len_new_utf16, url))

    final_entities = [e for e in final_entities if e.length > 0]
    return final_text, final_entities


async def apply_text_transformations(raw_text, original_entities, transformations):
    if raw_text is None:
        raw_text = ""

    parsed_text, parsed_entities = parse_markdown_manually(raw_text)
    result_text = parsed_text
    result_entities = copy.deepcopy(original_entities or []) + parsed_entities

    if transformations:
        if "replacements" in transformations:
            for old, new in transformations["replacements"]:
                if not old:
                    continue
                pattern = re.escape(old)
                matches = list(re.finditer(pattern, result_text))

                for match in reversed(matches):
                    start_py, end_py = match.span()
                    len_original = len_utf16(old)
                    len_new = len_utf16(new)
                    diff = len_new - len_original

                    start_utf16 = len_utf16(result_text[:start_py])
                    end_threshold = start_utf16 + len_original

                    for ent in result_entities:
                        if ent.offset >= end_threshold:
                            ent.offset += diff

                    result_text = result_text[:start_py] + new + result_text[end_py:]

        if "format" in transformations:
            template = transformations["format"]
            
            if "[[Message.Text]]" in template:
                parts = template.split("[[Message.Text]]")
                prefix_raw = parts[0]
                suffix_raw = parts[1] if len(parts) > 1 else ""

                prefix_text, prefix_entities = parse_markdown_manually(prefix_raw)
                suffix_text, suffix_entities = parse_markdown_manually(suffix_raw)

                offset_shift = len_utf16(prefix_text)
                for ent in result_entities:
                    ent.offset += offset_shift

                suffix_shift = len_utf16(prefix_text + result_text)
                for ent in suffix_entities:
                    ent.offset += suffix_shift

                result_text = prefix_text + result_text + suffix_text
                result_entities.extend(prefix_entities)
                result_entities.extend(suffix_entities)
            else:
                result_text, result_entities = parse_markdown_manually(template)

    result_text, result_entities = apply_custom_links(result_text, result_entities)

    return result_text, result_entities


async def add_watermark_to_image(image_data, watermark_text):
    try:
        image = Image.open(BytesIO(image_data))
        draw = ImageDraw.Draw(image)
        try:
            font = ImageFont.truetype("arial.ttf", 36)
        except IOError:
            try:
                font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 36)
            except IOError:
                font = ImageFont.load_default()
        width, height = image.size
        try:
            text_bbox = draw.textbbox((0, 0), watermark_text, font=font)
            text_width = text_bbox[2] - text_bbox[0]
            text_height = text_bbox[3] - text_bbox[1]
        except AttributeError:
            text_width, text_height = draw.textsize(watermark_text, font=font)
        x = (width - text_width) / 2
        y = height - text_height - 10
        draw.text((x + 2, y + 2), watermark_text, font=font, fill=(0, 0, 0, 128))
        draw.text((x, y), watermark_text, font=font, fill=(255, 255, 255, 200))
        output = BytesIO()
        image.save(output, format='JPEG')
        output.name = 'photo.jpg'
        output.seek(0)
        return output
    except Exception as e:
        logger.error(f"Erro ao adicionar marca d'água: {e}")
        output = BytesIO(image_data)
        output.name = 'photo.jpg'
        output.seek(0)
        return output


async def setup_message_handlers(client, storage, is_bot=False, bot_client=None):
    """
    Configura handlers. Se is_bot=True, configura APENAS a captura de comandos do bot.
    Se is_bot=False, configura APENAS o repasse de mensagens.
    """
    logger.info(f"Configurando manipuladores de mensagens para o cliente (Bot: {is_bot})")

    # =========================================================================
    # LÓGICA DO BOT (CAPTURA DE INPUT DO USUÁRIO) - EXECUTA E PARA
    # =========================================================================
    if is_bot:
        @client.on(events.NewMessage(incoming=True))
        async def handle_bot_incoming_message(event):
            sender_id = event.sender_id
            
            # Só processa se o usuário estiver em um estado de espera de input
            if sender_id in user_states:
                state = user_states[sender_id]
                
                # --- FLUXO DE CORREÇÃO DE LINK RESERVA (CORRIGIDO V2) ---
                if state.get('state') == 'AWAITING_NEW_BACKUP_LINK_FIX':
                    text = event.message.message.strip()
                    target_msg_id = state.get('target_msg_id')
                    teleshare = state.get('teleshare') 
                    
                    # 1. Validação de Entrada: Aceita Link (t.me) OU Mention (@)
                    is_link = "t.me/" in text or "telegram.me/" in text
                    is_mention = text.startswith("@")

                    if not is_link and not is_mention:
                        await event.respond("❌ Formato inválido. Envie um link válido (t.me/...) ou um @usuario. Tente novamente.")
                        raise events.StopPropagation # Permite tentar de novo sem perder o estado

                    new_backup_link = text
                    # Padroniza links para https
                    if is_link and not new_backup_link.startswith("http"):
                        new_backup_link = "https://" + new_backup_link
                    
                    try:
                        # Recupera a mensagem alvo
                        scheduled_msgs = teleshare.session_storage.get_scheduled_messages(active_only=True)
                        target_msg = next((m for m in scheduled_msgs if m['id'] == target_msg_id), None)
                        
                        if not target_msg:
                            await event.respond("❌ A mensagem agendada original não foi encontrada.")
                            if sender_id in user_states: del user_states[sender_id]
                            return

                        phone = target_msg['phone_number']
                        msg_data = target_msg['message_data']
                        msg_text = msg_data.get('text', '')
                        
                        # 2. REGEX ATUALIZADA: Encontra Links E @Mentions na mensagem original
                        # (Essencial para substituir o @bot que caiu)
                        regex = r'(https?://[a-zA-Z0-9\-\._~:/?#\[\]@!$&\'()*+,;=%]+)|((?:t|telegram)\.me/[a-zA-Z0-9\-\._~:/?#\[\]@!$&\'()*+,;=%]+)|(@[a-zA-Z][a-zA-Z0-9_]{4,31})'
                        
                        found_links = []
                        for match in re.finditer(regex, msg_text):
                            link = match.group(0)
                            if link.startswith('@'):
                                found_links.append(link)
                            else:
                                # Limpeza de pontuação
                                while link and link[-1] in {'.', ',', ')', ']', '!', '?'}:
                                    link = link[:-1]
                                # Padronização
                                if link.startswith('t.me/') or link.startswith('telegram.me/'):
                                    if not link.startswith('http'): link = 'https://' + link
                                found_links.append(link)
                        
                        # Adiciona links de botões, se houver
                        if msg_data.get('buttons'):
                            for btn in msg_data['buttons']:
                                if 'url' in btn: found_links.append(btn['url'])
                        
                        unique_links = list(set(found_links))
                        
                        if not unique_links:
                            await event.respond("⚠️ Não encontrei nenhum link ou @mention na mensagem original para associar este reserva. Cancelado.")
                            if sender_id in user_states: del user_states[sender_id]
                            return # Encerra limpo

                        count_updated = 0
                        
                        # Atualiza TODAS as mensagens desse usuário que contenham esses links/mentions
                        all_user_msgs = teleshare.session_storage.get_scheduled_messages(phone_number=phone, active_only=True)
                        
                        for msg in all_user_msgs:
                            m_data = msg['message_data']
                            m_text = m_data.get('text', '')
                            m_backups = m_data.get('backups', {})
                            modified = False
                            
                            for main_link in unique_links:
                                # Cria variantes para garantir match (com/sem https)
                                variants = [main_link]
                                if main_link.startswith('https://'): variants.append(main_link.replace('https://', ''))
                                if main_link.startswith('http://'): variants.append(main_link.replace('http://', ''))
                                
                                # Verifica presença no texto ou botões
                                has_link = any(v in m_text for v in variants)
                                if not has_link and m_data.get('buttons'):
                                    for b in m_data['buttons']:
                                        if b.get('url') in variants:
                                            has_link = True
                                            break
                                
                                if has_link:
                                    # Salva a reserva vinculada ao link/mention original
                                    m_backups[main_link] = new_backup_link
                                    modified = True
                            
                            if modified:
                                m_data['backups'] = m_backups
                                teleshare.session_storage.update_scheduled_message_data(msg['id'], m_data)
                                count_updated += 1
                        
                        await event.respond(
                            f"✅ **Sucesso!**\n\n"
                            f"O novo reserva `{new_backup_link}` foi cadastrado.\n"
                            f"📦 Aplicado em **{count_updated}** mensagens agendadas que citavam o original.",
                            buttons=get_main_menu()
                        )
                        
                    except Exception as e:
                        logger.error(f"Erro ao salvar novo backup via chat: {e}")
                        await event.respond(f"❌ Erro ao salvar: {e}")
                    
                    # Limpeza final segura
                    if sender_id in user_states:
                        del user_states[sender_id]
                    
                    # Interrompe a propagação para não acionar outros handlers
                    raise events.StopPropagation
        
        # Se for BOT, encerra aqui. Não registra handlers de repasse.
        return 

    # =========================================================================
    # LÓGICA DO USERBOT (REPASSE DE MENSAGENS)
    # =========================================================================

    @client.on(events.NewMessage)
    async def handle_new_message(event):
        # 1. Ignora mensagens se for o próprio usuário falando com o Bot (evita loop/bug de repasse)
        if event.out:
            # Tenta identificar se o destinatário é um bot (heurística básica por enquanto)
            # Para uma solução perfeita, precisaríamos saber o ID do Bot, mas vamos usar o estado.
            if event.sender_id in user_states:
                 return # Se o dono do userbot está configurando algo, não repasse as mensagens dele

        chat_id = str(event.chat_id)
        message = event.message
        grouped_id = getattr(message, 'grouped_id', None)

        me = await client.get_me()
        phone = me.phone

        redirections = storage.get_redirections(phone)
        if not redirections:
            return

        for redir_id, config in redirections.items():
            if chat_id in config["destinations"] and event.out:
                return

        for redir_id, config in redirections.items():
            if not config.get("active", True):
                continue
            if chat_id not in config["sources"]:
                continue
            if await should_filter_message(message, config["filters"]):
                continue
            if await filter_by_keyword(message, config.get("whitelist", []), config.get("blacklist", [])):
                continue

            if chat_id not in redirected_messages:
                redirected_messages[chat_id] = {}

            # ===================== ÁLBUNS =====================
            if grouped_id:
                album_key = f"{chat_id}_{grouped_id}_{redir_id}"
                albums_pending[album_key].append((message, config))

                await asyncio.sleep(0.7)
                if f"{album_key}_processed" in albums_pending:
                    continue
                albums_pending[f"{album_key}_processed"] = True
                album_messages = albums_pending[album_key]

                try:
                    for dest_id in list(config["destinations"]):
                        try:
                            files = []
                            caption = None
                            caption_entities = None

                            for msg, _ in album_messages:
                                if msg.raw_text:
                                    trans_config = config.get("transformations", {}).get("text", {})
                                    target_text, target_entities = await apply_text_transformations(
                                        msg.raw_text,
                                        msg.entities,
                                        trans_config
                                    )
                                    caption = target_text
                                    caption_entities = target_entities
                                    break

                            for album_msg, _ in album_messages:
                                file = album_msg.media
                                if hasattr(album_msg.media, 'photo') and config.get("transformations", {}).get("watermark"):
                                    img_bytes = await client.download_media(album_msg.media, bytes)
                                    file = await add_watermark_to_image(img_bytes, config["transformations"]["watermark"])
                                files.append(file)

                            sent = await client.send_file(
                                int(dest_id),
                                file=files,
                                caption=caption,
                                formatting_entities=caption_entities,
                                parse_mode=None,
                                album=True,
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )

                            sent_list = sent if isinstance(sent, list) else [sent]
                            for idx, (orig_msg, _) in enumerate(album_messages):
                                redirected_messages[chat_id][orig_msg.id] = redirected_messages[chat_id].get(orig_msg.id, {})
                                if idx < len(sent_list):
                                    redirected_messages[chat_id][orig_msg.id][dest_id] = sent_list[idx].id

                        except CHANNEL_INACTIVE_ERRORS as e:
                            await _handle_inactive_destination(client, bot_client, storage, phone, redir_id, dest_id, e)
                        except Exception as e:
                            logger.error(f"Erro ao enviar álbum para {dest_id}: {e}")
                finally:
                    # FIX: Limpeza robusta para evitar memory leak ou processamento duplicado
                    if dest_id == config["destinations"][-1]:
                        if album_key in albums_pending:
                            del albums_pending[album_key]
                        if f"{album_key}_processed" in albums_pending:
                            del albums_pending[f"{album_key}_processed"]
                continue

            # ===================== MENSAGENS NORMAIS =====================
            for dest_id in list(config["destinations"]):
                try:
                    # FIX: Reset explícito da variável para evitar ghost media
                    file_to_send = None

                    trans_config = config.get("transformations", {}).get("text", {})
                    target_text, target_entities = await apply_text_transformations(
                        message.raw_text or "",
                        message.entities,
                        trans_config
                    )

                    # FIX: Tratamento explícito de WebPage (Link Preview) vs Arquivo Real
                    is_web_page = isinstance(message.media, (MessageMediaWebPage, MessageMediaUnsupported))

                    if message.media and not is_web_page:
                        file_to_send = message.media
                        if hasattr(message.media, 'photo') and config.get("transformations", {}).get("watermark"):
                            img_bytes = await client.download_media(message.media, bytes)
                            file_to_send = await add_watermark_to_image(img_bytes, config["transformations"]["watermark"])

                    if file_to_send:
                        sent_message = await client.send_file(
                            int(dest_id),
                            file=file_to_send,
                            caption=target_text if target_text else None,
                            formatting_entities=target_entities,
                            parse_mode=None,
                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                        )
                    else:
                        sent_message = await client.send_message(
                            int(dest_id),
                            target_text or "",
                            formatting_entities=target_entities,
                            parse_mode=None,
                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None,
                            link_preview=True 
                        )

                    redirected_messages[chat_id][message.id] = redirected_messages[chat_id].get(message.id, {})
                    redirected_messages[chat_id][message.id][dest_id] = sent_message.id

                except CHANNEL_INACTIVE_ERRORS as e:
                    await _handle_inactive_destination(client, bot_client, storage, phone, redir_id, dest_id, e)
                except Exception as e:
                    logger.error(f"Erro ao enviar mensagem para {dest_id}: {e}")

    @client.on(events.MessageDeleted)
    async def handle_deleted_message(event):
        chat_id = str(event.chat_id)
        me = await client.get_me()
        phone = me.phone
        redirections = storage.get_redirections(phone)
        if not redirections or chat_id not in redirected_messages:
            return

        for msg_id in event.deleted_ids:
            if msg_id in redirected_messages.get(chat_id, {}):
                for dest_id, sent_id in redirected_messages[chat_id][msg_id].items():
                    try:
                        await client.delete_messages(int(dest_id), [sent_id])
                    except Exception as e:
                        logger.error(f"Erro ao deletar {sent_id} em {dest_id}: {e}")
                del redirected_messages[chat_id][msg_id]

    @client.on(events.MessageEdited)
    async def handle_edited_message(event):
        await handle_new_message(event)

    logger.info("Manipuladores de mensagens configurados com sucesso")