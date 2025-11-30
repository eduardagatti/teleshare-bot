# handlers/messages.py
import logging
import asyncio
import copy
import re
from collections import defaultdict
from io import BytesIO

from telethon import events
from PIL import Image, ImageDraw, ImageFont

from utils.filters import should_filter_message, filter_by_keyword

# Importação das Entidades
from telethon.tl.types import (
    MessageEntityBold, MessageEntityItalic, MessageEntityStrike, 
    MessageEntityUnderline, MessageEntityCode, MessageEntityPre, 
    MessageEntityTextUrl, MessageEntityCustomEmoji, MessageEntityMention,
    MessageEntityUrl, MessageEntityEmail, MessageEntityBotCommand,
    MessageEntitySpoiler
)

logger = logging.getLogger(__name__)

redirected_messages = {}
albums_pending = defaultdict(list)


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
    Implementa a lógica exata de substituição e REAJUSTE de offsets do teleshare.py.
    """
    if not text:
        return "", []

    final_text = text
    entities = []

    # Lista de padrões (ordem importa: links primeiro)
    patterns = [
        # Link: [texto](url)
        (r'\[(.*?)\]\((.*?)\)', MessageEntityTextUrl),
        # Negrito: **texto**
        (r'\*\*(.*?)\*\*', MessageEntityBold),
        # Itálico: __texto__
        (r'__(.*?)__', MessageEntityItalic),
        # Code: `texto`
        (r'`(.*?)`', MessageEntityCode),
    ]

    for pattern_re, EntityClass in patterns:
        # Encontra todas as ocorrências no texto ATUAL
        matches = list(re.finditer(pattern_re, final_text))
        
        # Iteramos de trás para frente para manter a integridade dos índices à esquerda imediata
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

            # --- CÁLCULO DE POSIÇÕES ANTES DA SUBSTITUIÇÃO ---
            # Posição inicial onde a entidade vai ficar (baseado no texto atual antes do corte)
            start_utf16 = len_utf16(final_text[:start_py])
            entity.offset = start_utf16
            
            # --- CÁLCULO DA DIFERENÇA DE TAMANHO (DELTA) ---
            # Quanto o texto vai encolher (ou crescer) com essa substituição?
            len_original_utf16 = len_utf16(full_match_str)
            len_new_utf16 = len_utf16(display_text)
            diff_utf16 = len_new_utf16 - len_original_utf16
            
            # Ponto de corte em UTF-16 (onde terminava a tag original)
            end_utf16_threshold = start_utf16 + len_original_utf16

            # --- SUBSTITUIÇÃO NO TEXTO ---
            final_text = final_text[:start_py] + display_text + final_text[end_py:]
            
            # Adiciona a nova entidade
            entities.append(entity)

            # --- CRUCIAL: AJUSTAR ENTIDADES EXISTENTES ---
            # Como alteramos o tamanho do texto, todas as entidades que estão 
            # À DIREITA deste ponto precisam ser deslocadas pelo 'diff_utf16'.
            # Isso inclui entidades criadas em iterações anteriores (outros patterns) 
            # ou na mesma iteração (matches posteriores processados antes devido ao reversed).
            
            for ent in entities:
                # Se a entidade é a própria que acabamos de criar, ignoramos (já está certa)
                if ent is entity:
                    continue
                
                # Se a entidade começa DEPOIS de onde cortamos, empurra ela
                if ent.offset >= end_utf16_threshold:
                    ent.offset += diff_utf16
                
                # Se a entidade estava DENTRO da área modificada (conflito), removemos
                elif ent.offset >= start_utf16 and (ent.offset + ent.length) <= end_utf16_threshold:
                    # Em teoria não deve acontecer se os markdowns não se sobrepõem, 
                    # mas por segurança zeramos para filtrar depois
                    ent.length = 0

    # Limpeza final de entidades inválidas
    entities = [e for e in entities if e.length > 0]
    
    return final_text, entities

async def apply_text_transformations(text, original_entities, transformations):
    if text is None:
        text = ""
        
    if not transformations:
        return text, original_entities

    result_text = text
    # Copia profunda
    result_entities = copy.deepcopy(original_entities) if original_entities else []

    # 1. Substituições Simples
    if "replacements" in transformations:
        for old, new in transformations["replacements"]:
            result_text = result_text.replace(old, new)

    # 2. Formato (Template)
    if "format" in transformations:
        template = transformations["format"]
        
        if "[[Message.Text]]" in template:
            parts = template.split("[[Message.Text]]")
            prefix_raw = parts[0]
            suffix_raw = parts[1] if len(parts) > 1 else ""

            # A. Parse Manual (Texto Limpo + Entidades)
            prefix_text, prefix_entities = parse_markdown_manually(prefix_raw)
            suffix_text, suffix_entities = parse_markdown_manually(suffix_raw)

            # B. Calcula Shift
            offset_shift = len_utf16(prefix_text)

            # C. Ajusta Originais
            shifted_original_entities = []
            for ent in result_entities:
                ent.offset += offset_shift
                shifted_original_entities.append(ent)
            
            # D. Ajusta Sufixo
            # O offset começa após (Prefixo Limpo + Texto Original)
            current_text_len = len_utf16(prefix_text + result_text)
            
            shifted_suffix_entities = []
            for ent in suffix_entities:
                ent.offset += current_text_len
                shifted_suffix_entities.append(ent)

            # E. Combina Tudo
            result_text = prefix_text + result_text + suffix_text
            result_entities = prefix_entities + shifted_original_entities + shifted_suffix_entities
            
        else:
            result_text, result_entities = parse_markdown_manually(template)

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


async def setup_message_handlers(client, storage):
    logger.info("Configurando manipuladores de mensagens para o cliente")

    @client.on(events.NewMessage)
    async def handle_new_message(event):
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

                for dest_id in config["destinations"]:
                    try:
                        files = []
                        caption = None
                        caption_entities = None

                        for msg, _ in album_messages:
                            if msg.text:
                                trans_config = config.get("transformations", {}).get("text", {})
                                target_text, target_entities = await apply_text_transformations(
                                    msg.text, 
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

                    except Exception as e:
                        logger.error(f"Erro ao enviar álbum para {dest_id}: {e}")

                if dest_id == config["destinations"][-1]:
                    del albums_pending[album_key]
                continue

            # ===================== MENSAGENS NORMAIS =====================
            for dest_id in config["destinations"]:
                try:
                    trans_config = config.get("transformations", {}).get("text", {})
                    target_text, target_entities = await apply_text_transformations(
                        message.text, 
                        message.entities, 
                        trans_config
                    )

                    file = message.media
                    if message.media and hasattr(message.media, 'photo') and config.get("transformations", {}).get("watermark"):
                        img_bytes = await client.download_media(message.media, bytes)
                        file = await add_watermark_to_image(img_bytes, config["transformations"]["watermark"])

                    if message.media:
                        sent_message = await client.send_file(
                            int(dest_id),
                            file=file,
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
                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                        )

                    redirected_messages[chat_id][message.id] = redirected_messages[chat_id].get(message.id, {})
                    redirected_messages[chat_id][message.id][dest_id] = sent_message.id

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