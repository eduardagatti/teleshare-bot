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

# Importação das Entidades (A MESMA lista do teleshare.py)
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

# --- LÓGICA DO TELESHARE.PY ---
def len_utf16(text):
    """Contagem de caracteres compatível com Telegram (UTF-16)"""
    if not text:
        return 0
    return len(text.encode('utf-16-le')) // 2

def parse_markdown_manually(text):
    """
    Processa Markdown simples (Bold, Italic, Link) manualmente,
    usando a MESMA lógica de substituição e cálculo de offset do teleshare.py.
    """
    if not text:
        return "", []

    final_text = text
    entities = []

    # Dicionário de padrões para processar
    # Ordem importa: Links primeiro para evitar que ** quebrem links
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
        # Encontra todas as ocorrências
        matches = list(re.finditer(pattern_re, final_text))
        
        # Itera de trás para frente para não quebrar índices
        for match in reversed(matches):
            start_py, end_py = match.span()
            full_match = match.group(0)
            
            if EntityClass == MessageEntityTextUrl:
                display_text = match.group(1)
                url = match.group(2)
                # Cria a entidade de link
                ent_len = len(display_text.encode('utf-16-le')) // 2
                entity = MessageEntityTextUrl(0, ent_len, url) # Offset será corrigido depois
            else:
                display_text = match.group(1)
                # Cria a entidade de formatação
                ent_len = len(display_text.encode('utf-16-le')) // 2
                entity = EntityClass(0, ent_len)

            # Substituição no Texto
            final_text = final_text[:start_py] + display_text + final_text[end_py:]

            # --- CÁLCULO DE OFFSETS EM UTF-16 ---
            # Posição onde o texto começa no formato final
            start_utf16 = len(final_text[:start_py].encode('utf-16-le')) // 2
            
            # Atualiza o offset da entidade criada
            entity.offset = start_utf16
            
            # Adiciona à lista
            entities.append(entity)
            
            # Ajusta offsets das entidades que já existiam e estavam DEPOIS desta substituição
            # (Como estamos iterando reverso, "já existiam" significa que estavam à direita)
            
            # Diferença de tamanho: (Tamanho Novo) - (Tamanho Antigo)
            len_original_utf16 = len(full_match.encode('utf-16-le')) // 2
            len_new_utf16 = len(display_text.encode('utf-16-le')) // 2
            diff = len_new_utf16 - len_original_utf16
            
            # Se houver outras entidades capturadas em passadas anteriores (que estariam à direita)
            # Elas precisam ser deslocadas pelo 'diff'
            # (Neste loop simplificado, processamos por tipo, então isso é menos crítico, 
            # mas mantemos a consistência se expandirmos para aninhamento)

    return final_text, entities

async def apply_text_transformations(text, original_entities, transformations):
    """
    Aplica o template e funde as entidades usando a lógica manual.
    """
    if text is None:
        text = ""
        
    if not transformations:
        return text, original_entities

    result_text = text
    # Copia entidades originais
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

            # A. Processa Markdown Manualmente para Prefixo e Sufixo
            prefix_text, prefix_entities = parse_markdown_manually(prefix_raw)
            suffix_text, suffix_entities = parse_markdown_manually(suffix_raw)

            # B. Calcula o Shift (Deslocamento) para a mensagem original
            offset_shift = len_utf16(prefix_text)

            # C. Ajusta as entidades da mensagem original
            shifted_original_entities = []
            for ent in result_entities:
                ent.offset += offset_shift
                shifted_original_entities.append(ent)
            
            # D. Ajusta as entidades do sufixo
            # O offset delas começa após (Prefixo + Texto Original)
            current_text_len = len_utf16(prefix_text + result_text)
            
            shifted_suffix_entities = []
            for ent in suffix_entities:
                ent.offset += current_text_len
                shifted_suffix_entities.append(ent)

            # E. Combina tudo
            result_text = prefix_text + result_text + suffix_text
            result_entities = prefix_entities + shifted_original_entities + shifted_suffix_entities
            
        else:
            # Substituição total (sem mensagem original)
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

        # Ignora mensagens do próprio bot nos destinos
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

                        # Legenda do álbum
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

                        # Mídias do álbum + watermark
                        for album_msg, _ in album_messages:
                            file = album_msg.media
                            if hasattr(album_msg.media, 'photo') and config.get("transformations", {}).get("watermark"):
                                img_bytes = await client.download_media(album_msg.media, bytes)
                                file = await add_watermark_to_image(img_bytes, config["transformations"]["watermark"])
                            files.append(file)

                        # Envio MANUAL (parse_mode=None para não conflitar com nossas entidades)
                        sent = await client.send_file(
                            int(dest_id),
                            file=files,
                            caption=caption,
                            formatting_entities=caption_entities,
                            parse_mode=None,
                            album=True,
                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                        )

                        # Registro IDs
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
                    # Aplica transformação Manual (Template + Entidades Originais)
                    trans_config = config.get("transformations", {}).get("text", {})
                    target_text, target_entities = await apply_text_transformations(
                        message.text, 
                        message.entities, 
                        trans_config
                    )

                    # Prepara arquivo (com watermark se necessário)
                    file = message.media
                    if message.media and hasattr(message.media, 'photo') and config.get("transformations", {}).get("watermark"):
                        img_bytes = await client.download_media(message.media, bytes)
                        file = await add_watermark_to_image(img_bytes, config["transformations"]["watermark"])

                    # Envio MANUAL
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

                    # Registro para delete/edit
                    redirected_messages[chat_id][message.id] = redirected_messages[chat_id].get(message.id, {})
                    redirected_messages[chat_id][message.id][dest_id] = sent_message.id

                except Exception as e:
                    logger.error(f"Erro ao enviar mensagem para {dest_id}: {e}")

    # Delete e Edit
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