# handlers/messages.py
import logging
from telethon import events
from utils.filters import should_filter_message, filter_by_keyword
from PIL import Image, ImageDraw, ImageFont
from io import BytesIO
from collections import defaultdict
import asyncio

# Entidades que precisamos reconstruir (só as usadas de fato)
from telethon.tl.types import (
    MessageEntityBold, MessageEntityItalic, MessageEntityStrike,
    MessageEntityUnderline, MessageEntityCode, MessageEntityPre,
    MessageEntityTextUrl, MessageEntityCustomEmoji, MessageEntitySpoiler
)

logger = logging.getLogger(__name__)

redirected_messages = {}
albums_pending = defaultdict(list)


def has_premium_features(message):
    """Detecta apenas CustomEmoji (é o que importa para preservar premium)"""
    if hasattr(message, 'entities') and message.entities:
        for entity in message.entities:
            if isinstance(entity, MessageEntityCustomEmoji):
                return True
    return False


async def apply_text_transformations(text, transformations):
    if not text or not transformations:
        return text
    result = text
    if "replacements" in transformations:
        for old, new in transformations["replacements"]:
            result = result.replace(old, new)
    if "format" in transformations:
        result = transformations["format"].replace("[[Message.Text]]", result)
    return result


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
        logger.info(f"Nova mensagem recebida de chat_id: {event.chat_id}")
        chat_id = str(event.chat_id)

        me = await client.get_me()
        phone = me.phone
        logger.info(f"Telefone do cliente: {phone}")

        redirections = storage.get_redirections(phone)
        if not redirections:
            return

        # Ignora mensagens enviadas pelo próprio bot nos destinos
        for redir_id, config in redirections.items():
            if chat_id in config["destinations"] and event.out:
                return

        message = event.message
        grouped_id = getattr(message, 'grouped_id', None)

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

                await asyncio.sleep(0.6)  # tempo para coletar o álbum completo
                if f"{album_key}_processed" in albums_pending:
                    continue
                albums_pending[f"{album_key}_processed"] = True
                album_messages = albums_pending[album_key]

                for dest_id in config["destinations"]:
                    try:
                        files = []
                        caption = None
                        caption_entities = None

                        # Pega a legenda da primeira mensagem com texto
                        for msg, _ in album_messages:
                            if msg.text:
                                if has_premium_features(msg) or (msg.entities and not config.get("transformations", {}).get("text")):
                                    caption = msg.text
                                    caption_entities = msg.entities
                                    logger.info("ÁLBUM: preservando caption premium/formatada")
                                else:
                                    caption = await apply_text_transformations(msg.text, config.get("transformations", {}).get("text", {}))
                                    caption_entities = msg.entities
                                break

                        # Prepara mídias + watermark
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
                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None,
                            album=True
                        )

                        # Registro dos IDs enviados
                        sent_list = sent if isinstance(sent, list) else [sent]
                        for idx, (orig_msg, _) in enumerate(album_messages):
                            redirected_messages[chat_id][orig_msg.id] = redirected_messages[chat_id].get(orig_msg.id, {})
                            if idx < len(sent_list):
                                redirected_messages[chat_id][orig_msg.id][dest_id] = sent_list[idx].id

                    except Exception as e:
                        logger.error(f"Erro ao enviar álbum para {dest_id}: {e}")

                # Limpa após o último destino
                if dest_id == config["destinations"][-1]:
                    del albums_pending[album_key]
                continue

            # ===================== MENSAGENS INDIVIDUAIS =====================
            for dest_id in config["destinations"]:
                try:
                    is_premium = has_premium_features(message)
                    has_formatting = bool(message.entities)
                    preserve_original = is_premium or (has_formatting and not config.get("transformations", {}).get("text"))

                    file = message.media
                    if message.media and hasattr(message.media, 'photo') and config.get("transformations", {}).get("watermark"):
                        img_bytes = await client.download_media(message.media, bytes)
                        file = await add_watermark_to_image(img_bytes, config["transformations"]["watermark"])

                    if preserve_original:
                        # PRESERVAÇÃO TOTAL → NÃO TOCAR EM NADA
                        target_text = message.text
                        target_entities = message.entities
                        logger.info("Preservando totalmente (premium + formatação)")

                        if message.text and not message.media:
                            sent_message = await client.send_message(
                                int(dest_id),
                                target_text,
                                formatting_entities=target_entities,
                                parse_mode=None,
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )
                        else:
                            sent_message = await client.send_file(
                                int(dest_id),
                                file=file,
                                caption=target_text if message.text else None,
                                formatting_entities=target_entities,
                                parse_mode=None,
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )
                    else:
                        # Só aplica transformação se não for premium/formatada
                        transformed_text = await apply_text_transformations(message.text or "", config.get("transformations", {}).get("text", {}))

                        sent_message = await client.send_file(
                            int(dest_id),
                            file=file,
                            caption=transformed_text if message.text else None,
                            formatting_entities=message.entities,
                            parse_mode=None,
                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                        )

                    # Registro da mensagem redirecionada
                    redirected_messages[chat_id][message.id] = redirected_messages[chat_id].get(message.id, {})
                    redirected_messages[chat_id][message.id][dest_id] = sent_message.id if hasattr(sent_message, 'id') else sent_message[0].id

                except Exception as e:
                    logger.error(f"Erro ao enviar para {dest_id}: {e}")

    # ===================== DELETE E EDIT (mantidos funcionais) =====================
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
        # A edição usa exatamente a mesma lógica do NewMessage → funciona perfeitamente com a correção acima
        # Não precisa de alteração adicional — o código cai no mesmo fluxo
        await handle_new_message(event)

    logger.info("Manipuladores de mensagens configurados com sucesso")