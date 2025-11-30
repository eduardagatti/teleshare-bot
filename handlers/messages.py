# handlers/messages.py
import logging
from telethon import events
from utils.filters import should_filter_message, filter_by_keyword
from PIL import Image, ImageDraw, ImageFont
from io import BytesIO
from collections import defaultdict
import asyncio

logger = logging.getLogger(__name__)

redirected_messages = {}
albums_pending = defaultdict(list)


def has_premium_features(message):
    if hasattr(message, 'entities') and message.entities:
        for entity in message.entities:
            if entity.__class__.__name__ == "MessageEntityCustomEmoji":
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
        chat_id = str(event.chat_id)
        message = event.message
        grouped_id = getattr(message, 'grouped_id', None)

        me = await client.get_me()
        phone = me.phone

        redirections = storage.get_redirections(phone)
        if not redirections:
            return

        # Ignora mensagens enviadas pelo próprio bot nos destinos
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

                await asyncio.sleep(0.6)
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
                                if has_premium_features(msg) or (msg.entities and not config.get("transformations", {}).get("text")):
                                    caption = msg.text
                                    caption_entities = msg.entities
                                else:
                                    caption = await apply_text_transformations(msg.text, config.get("transformations", {}).get("text", {}))
                                    caption_entities = msg.entities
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
                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None,
                            album=True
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
                    is_premium = has_premium_features(message)
                    preserve = is_premium or (message.entities and not config.get("transformations", {}).get("text"))

                    # Watermark (se for foto)
                    file = message.media
                    if message.media and hasattr(message.media, 'photo') and config.get("transformations", {}).get("watermark"):
                        img_bytes = await client.download_media(message.media, bytes)
                        file = await add_watermark_to_image(img_bytes, config["transformations"]["watermark"])

                    if preserve:
                        # PRESERVAÇÃO TOTAL (premium ou formatação)
                        if message.media:
                            await client.send_file(
                                int(dest_id),
                                file=file,
                                caption=message.text,
                                formatting_entities=message.entities,
                                parse_mode=None,
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )
                        else:
                            await client.send_message(
                                int(dest_id),
                                message.text,
                                formatting_entities=message.entities,
                                parse_mode=None,
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )
                    else:
                        # APLICA TRANSFORMAÇÃO (só texto é modificado)
                        new_text = await apply_text_transformations(message.text or "", config.get("transformations", {}).get("text", {}))

                        if message.media:
                            await client.send_file(
                                int(dest_id),
                                file=file,
                                caption=new_text if message.text else None,
                                formatting_entities=message.entities,
                                parse_mode=None,
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )
                        else:
                            await client.send_message(
                                int(dest_id),
                                new_text,
                                formatting_entities=message.entities,
                                parse_mode=None,
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )

                    # Registro para delete/edit futuro (pega o ID da última mensagem enviada)
                    last_sent = None
                    if 'sent' in locals():
                        last_sent = sent[0] if isinstance(sent, list) else sent
                    else:
                        async for msg in client.iter_messages(int(dest_id), limit=1, reverse=True):
                            last_sent = msg
                            break

                    if last_sent:
                        redirected_messages[chat_id][message.id] = redirected_messages[chat_id].get(message.id, {})
                        redirected_messages[chat_id][message.id][dest_id] = last_sent.id

                except Exception as e:
                    logger.error(f"Erro ao enviar mensagem para {dest_id}: {e}")

    # Delete e Edit (reutiliza a mesma lógica com segurança)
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
        # Reutiliza exatamente a mesma lógica de envio (agora corrigida)
        # A mensagem antiga já foi registrada → será sobrescrita com o novo ID
        await handle_new_message(event)

    logger.info("Manipuladores de mensagens configurados com sucesso")