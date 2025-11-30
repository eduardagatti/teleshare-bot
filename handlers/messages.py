# handlers/messages.py
import logging
import asyncio
import copy
from collections import defaultdict
from io import BytesIO

from telethon import events
# Importamos o parser de markdown oficial do Telethon
from telethon.extensions import markdown
from PIL import Image, ImageDraw, ImageFont

from utils.filters import should_filter_message, filter_by_keyword

# Importação das Entidades (igual ao teleshare.py para consistência)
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
    """Verifica se a mensagem contém emojis premium"""
    if hasattr(message, 'entities') and message.entities:
        for entity in message.entities:
            if isinstance(entity, MessageEntityCustomEmoji):
                return True
    return False

def len_utf16(text):
    """
    Calcula o comprimento do texto em UTF-16 (le).
    Isso é crucial para alinhar entidades com emojis corretamente.
    Igual à lógica usada no teleshare.py
    """
    if not text:
        return 0
    return len(text.encode('utf-16-le')) // 2

async def apply_text_transformations(text, entities, transformations):
    """
    Aplica transformações ao texto e AJUSTA as entidades.
    1. Processa o Markdown do template (cabeçalho/rodapé).
    2. Mantém as entidades da mensagem original, deslocando seus offsets.
    """
    if text is None:
        text = ""
        
    # Se não houver transformações, retorna original intacto
    if not transformations:
        return text, entities

    result_text = text
    # Copia as entidades originais para não alterar o objeto da mensagem
    result_entities = copy.deepcopy(entities) if entities else []

    # 1. Substituições Simples (Cuidado: alterar tamanho do texto aqui pode desalinhar entidades internas)
    if "replacements" in transformations:
        for old, new in transformations["replacements"]:
            result_text = result_text.replace(old, new)

    # 2. Formato (Template/Header/Footer)
    if "format" in transformations:
        template = transformations["format"]
        
        # Verifica se o template contém o placeholder da mensagem original
        if "[[Message.Text]]" in template:
            parts = template.split("[[Message.Text]]")
            prefix_md = parts[0]
            suffix_md = parts[1] if len(parts) > 1 else ""

            # A. Processa o Markdown do Prefixo (ex: "**Encaminhado**: ")
            # O parser retorna o texto limpo e as entidades geradas
            prefix_text, prefix_entities = markdown.parse(prefix_md)
            
            # B. Processa o Markdown do Sufixo
            suffix_text, suffix_entities = markdown.parse(suffix_md)

            # C. Calcula o deslocamento (offset) necessário para a mensagem original
            # Usamos len_utf16 para garantir precisão com emojis
            offset_shift = len_utf16(prefix_text)

            # D. Ajusta as entidades da mensagem original (empurra para a direita)
            shifted_original_entities = []
            for ent in result_entities:
                ent.offset += offset_shift
                shifted_original_entities.append(ent)
            
            # E. Ajusta as entidades do sufixo (elas vêm depois de tudo)
            # O offset inicial do sufixo é (Tamanho Prefixo + Tamanho Mensagem Original)
            original_len_utf16 = len_utf16(result_text)
            suffix_start_offset = offset_shift + original_len_utf16
            
            shifted_suffix_entities = []
            for ent in suffix_entities:
                ent.offset += suffix_start_offset
                shifted_suffix_entities.append(ent)

            # F. Combina tudo no resultado final
            result_text = prefix_text + result_text + suffix_text
            result_entities = prefix_entities + shifted_original_entities + shifted_suffix_entities
            
        else:
            # Se o template não tem placeholder, ele substitui a mensagem inteira
            # Nesse caso, apenas parseamos o template como novo texto
            result_text, result_entities = markdown.parse(template)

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

                        # Envio com parse_mode=None para preservar nossas entidades manuais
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
                    # Aplica transformação de texto + template + entidades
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

                    # Envio com parse_mode=None e formatting_entities manuais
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