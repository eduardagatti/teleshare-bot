import logging
from telethon import events
from telethon.tl.types import (
    MessageEntityBold,
    MessageEntityItalic,
    MessageEntityStrike,
    MessageEntityCustomEmoji,
)
from utils.filters import should_filter_message, filter_by_keyword
from io import BytesIO
from collections import defaultdict
import asyncio
from PIL import Image, ImageDraw, ImageFont

# Configuração de logging
logger = logging.getLogger(__name__)

# Dicionário para rastrear mensagens redirecionadas: {chat_origem: {msg_id_origem: {chat_destino: msg_id_destino}}}
redirected_messages = {}

# Dicionário para rastrear mensagens de álbum pendentes
albums_pending = defaultdict(list)


# Função para verificar se mensagem contém recursos premium (foco em emojis customizados)
def has_premium_features(message):
    """Verifica se a mensagem contém recursos premium, como emojis customizados."""
    if hasattr(message, "entities") and message.entities:
        for entity in message.entities:
            if isinstance(entity, MessageEntityCustomEmoji):
                logger.info(f"Emoji premium detectado: {entity}")
                return True
    return False


# Função para aplicar transformações ao texto
async def apply_text_transformations(text, transformations):
    """Aplica transformações ao texto da mensagem."""
    if not text or not transformations:
        return text

    result = text

    # Substituições simples
    if "replacements" in transformations:
        for old, new in transformations["replacements"]:
            result = result.replace(old, new)

    # Substituições com regex (se implementado no futuro)
    if "regex_replacements" in transformations:
        import re

        for pattern, repl in transformations["regex_replacements"]:
            try:
                result = re.sub(pattern, repl, result)
            except Exception as e:
                logger.error(f"Erro em regex {pattern}: {e}")

    # Formato personalizado (adicionar prefixo/sufixo)
    if "format" in transformations:
        format_template = transformations["format"]
        result = format_template.replace("[[Message.Text]]", result)

    return result


# Função para adicionar marca d'água a uma imagem
async def add_watermark_to_image(image_data, watermark_text):
    """Adiciona marca d'água a uma imagem."""
    try:
        image = Image.open(BytesIO(image_data))
        draw = ImageDraw.Draw(image)

        try:
            font = ImageFont.truetype("arial.ttf", 36)
        except IOError:
            try:
                font = ImageFont.truetype(
                    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 36
                )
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
        image.save(output, format="JPEG")
        output.name = "photo.jpg"
        output.seek(0)
        return output
    except Exception as e:
        logger.error(f"Erro ao adicionar marca d'água: {e}")
        output = BytesIO(image_data)
        output.name = "photo.jpg"
        output.seek(0)
        return output


# Função para ajustar entidades após transformações de texto
async def adjust_entities(original_text, transformed_text, entities):
    """Ajusta as entidades (ex.: negrito, itálico, tachado, emojis premium) após transformações no texto."""
    if not entities or original_text == transformed_text:
        return entities

    clean_text = original_text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")

    if clean_text == transformed_text:
        adjusted = []
        for entity in entities:
            entity_text = original_text[entity.offset : entity.offset + entity.length]
            clean_entity_text = entity_text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
            new_offset = transformed_text.find(clean_entity_text)
            if new_offset != -1:
                new_length = len(clean_entity_text)
                if isinstance(entity, MessageEntityCustomEmoji):
                    adjusted.append(
                        MessageEntityCustomEmoji(
                            offset=new_offset, length=new_length, document_id=entity.document_id
                        )
                    )
                elif isinstance(entity, MessageEntityBold):
                    adjusted.append(MessageEntityBold(offset=new_offset, length=new_length))
                elif isinstance(entity, MessageEntityItalic):
                    adjusted.append(MessageEntityItalic(offset=new_offset, length=new_length))
                elif isinstance(entity, MessageEntityStrike):
                    adjusted.append(MessageEntityStrike(offset=new_offset, length=new_length))
                else:
                    adjusted.append(entity.__class__(offset=new_offset, length=new_length))
        return adjusted if adjusted else None

    adjusted = []
    for entity in entities:
        entity_text = original_text[entity.offset : entity.offset + entity.length]
        clean_entity_text = entity_text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
        if clean_entity_text in transformed_text:
            new_offset = transformed_text.find(clean_entity_text)
            new_length = len(clean_entity_text)
            if isinstance(entity, MessageEntityCustomEmoji):
                adjusted.append(
                    MessageEntityCustomEmoji(
                        offset=new_offset, length=new_length, document_id=entity.document_id
                    )
                )
            elif isinstance(entity, MessageEntityBold):
                adjusted.append(MessageEntityBold(offset=new_offset, length=new_length))
            elif isinstance(entity, MessageEntityItalic):
                adjusted.append(MessageEntityItalic(offset=new_offset, length=new_length))
            elif isinstance(entity, MessageEntityStrike):
                adjusted.append(MessageEntityStrike(offset=new_offset, length=new_length))
            else:
                adjusted.append(entity.__class__(offset=new_offset, length=new_length))
        else:
            continue

    return adjusted if adjusted else None


# Configuração dos handlers de mensagens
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
            logger.info(f"Sem redirecionamentos configurados para {phone}")
            return

        for redir_id, config in redirections.items():
            if chat_id in config["destinations"] and event.out:
                logger.info(f"Mensagem ignorada: enviada pelo bot no destino {chat_id} via {redir_id}")
                return

        message = event.message
        logger.info(f"Processando mensagem de chat_id: {chat_id}")

        grouped_id = getattr(message, "grouped_id", None)

        for redir_id, config in redirections.items():
            logger.info(f"Verificando redirecionamento: {redir_id}")
            if not config.get("active", True):
                logger.info(f"Redirecionamento {redir_id} inativo")
                continue

            if chat_id not in config["sources"]:
                logger.info(f"chat_id {chat_id} não está nas fontes de {redir_id}: {config['sources']}")
                continue

            if await should_filter_message(message, config["filters"]):
                logger.info(f"Mensagem filtrada por tipo: {redir_id}")
                continue

            whitelist = config.get("whitelist", [])
            blacklist = config.get("blacklist", [])
            if await filter_by_keyword(message, whitelist, blacklist):
                logger.info(f"Mensagem filtrada por palavra-chave: {redir_id}")
                continue

            if chat_id not in redirected_messages:
                redirected_messages[chat_id] = {}

            if grouped_id:
                album_key = f"{chat_id}_{grouped_id}_{redir_id}"
                albums_pending[album_key].append((message, config))

                await asyncio.sleep(0.5)

                if f"{album_key}_processed" in albums_pending:
                    continue

                albums_pending[f"{album_key}_processed"] = True

                album_messages = albums_pending[album_key]

                if len(album_messages) >= 1:
                    for dest_id in config["destinations"]:
                        try:
                            files = []
                            caption = None
                            entities = None
                            caption_msg = None
                            for msg, _ in album_messages:
                                if msg.text:
                                    caption_msg = msg
                                    caption = caption_msg.text
                                    entities = (
                                        caption_msg.entities
                                        if hasattr(caption_msg, "entities")
                                        else None
                                    )
                                    logger.info(
                                        f"Enviando álbum para {dest_id} com legenda: '{caption}', Entidades: {entities}"
                                    )
                                    if entities:
                                        for entity in entities:
                                            logger.info(
                                                f"Entidade da legenda: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                            )
                                    if has_premium_features(caption_msg) or (
                                        entities and not config.get("transformations", {}).get("text")
                                    ):
                                        clean_caption = caption.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                                        adjusted_entities = await adjust_entities(
                                            caption, clean_caption, entities
                                        )
                                        caption = clean_caption
                                        entities = adjusted_entities
                                        if adjusted_entities:
                                            for entity in adjusted_entities:
                                                logger.info(
                                                    f"Entidade ajustada da legenda: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                                )
                                    elif config.get("transformations", {}).get("text"):
                                        transformed_caption = await apply_text_transformations(
                                            caption_msg.text, config["transformations"]["text"]
                                        )
                                        clean_caption = transformed_caption.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                                        adjusted_entities = await adjust_entities(
                                            caption_msg.text, clean_caption, entities
                                        )
                                        caption = clean_caption
                                        entities = adjusted_entities
                                        logger.info(
                                            f"Legenda transformada: '{transformed_caption}', Entidades ajustadas: {adjusted_entities}"
                                        )
                                        if adjusted_entities:
                                            for entity in adjusted_entities:
                                                logger.info(
                                                    f"Entidade ajustada da legenda: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                                )
                                    break

                            for album_msg, _ in album_messages:
                                if hasattr(album_msg.media, "photo") and config.get(
                                    "transformations", {}
                                ).get("watermark"):
                                    try:
                                        image_bytes = await client.download_media(
                                            album_msg.media, bytes
                                        )
                                        watermarked_image = await add_watermark_to_image(
                                            image_bytes, config["transformations"]["watermark"]
                                        )
                                        files.append(watermarked_image)
                                        logger.info(f"Marca d'água aplicada a imagem em álbum")
                                    except Exception as e:
                                        logger.error(f"Erro ao aplicar marca d'água: {e}")
                                        files.append(album_msg.media)
                                else:
                                    files.append(album_msg.media)

                            try:
                                sent_messages = await client.send_file(
                                    int(dest_id),
                                    file=files,
                                    caption=caption,
                                    formatting_entities=entities if entities else None,
                                    parse_mode=None,
                                    reply_to=message.reply_to_msg_id
                                    if config.get("process_reply", False)
                                    else None,
                                    album=True,
                                )
                                logger.info(
                                    f"Álbum com {len(files)} mídia(s) e legenda enviado para {dest_id} via {redir_id} - Legenda enviada: '{caption}', Entidades: {entities}"
                                )
                            except Exception as e:
                                logger.error(f"Erro ao enviar álbum com legenda: {e}")
                                sent_messages = await client.send_file(
                                    int(dest_id),
                                    file=files,
                                    reply_to=message.reply_to_msg_id
                                    if config.get("process_reply", False)
                                    else None,
                                    album=True,
                                )
                                logger.info(
                                    f"Álbum com {len(files)} mídia(s) enviado (sem legenda) para {dest_id} via {redir_id}"
                                )

                            for idx, (album_msg, _) in enumerate(album_messages):
                                redirected_messages[chat_id][album_msg.id] = redirected_messages[
                                    chat_id
                                ].get(album_msg.id, {})
                                if isinstance(sent_messages, list) and idx < len(sent_messages):
                                    redirected_messages[chat_id][album_msg.id][dest_id] = (
                                        sent_messages[idx].id
                                    )
                                else:
                                    redirected_messages[chat_id][album_msg.id][dest_id] = (
                                        sent_messages.id
                                    )

                        except Exception as e:
                            logger.error(f"Erro ao processar álbum para {dest_id}: {e}")

                        if dest_id == config["destinations"][-1]:
                            del albums_pending[album_key]
                    continue

            for dest_id in config["destinations"]:
                try:
                    is_premium = has_premium_features(message)
                    entities = message.entities if hasattr(message, "entities") else None

                    if message.text and not message.media:
                        logger.info(f"Texto original: '{message.text}', Entidades: {entities}")
                        clean_text = message.text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                        if is_premium or (
                            entities and not config.get("transformations", {}).get("text")
                        ):
                            if entities:
                                for entity in entities:
                                    logger.info(
                                        f"Entidade: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                    )
                            adjusted_entities = await adjust_entities(
                                message.text, clean_text, entities
                            )
                            if adjusted_entities:
                                for entity in adjusted_entities:
                                    logger.info(
                                        f"Entidade ajustada: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                    )
                            try:
                                sent_message = await client.send_message(
                                    int(dest_id),
                                    clean_text,
                                    formatting_entities=adjusted_entities if adjusted_entities else None,
                                    parse_mode=None,
                                    reply_to=message.reply_to_msg_id
                                    if config.get("process_reply", False)
                                    else None,
                                )
                                logger.info(
                                    f"Mensagem premium ou formatada enviada para {dest_id} via {redir_id} - Texto enviado: '{clean_text}', Entidades: {adjusted_entities}"
                                )
                            except Exception as e:
                                logger.error(f"Erro ao enviar com entidades: {e}")
                                sent_message = await client.send_message(
                                    int(dest_id),
                                    clean_text,
                                    parse_mode=None,
                                    reply_to=message.reply_to_msg_id
                                    if config.get("process_reply", False)
                                    else None,
                                )
                                logger.info(
                                    f"Texto simples enviado para {dest_id} via {redir_id} - Texto enviado: '{clean_text}' (sem entidades)"
                                )
                        else:
                            transformed_text = (
                                await apply_text_transformations(
                                    message.text, config.get("transformations", {}).get("text", {})
                                )
                                if config.get("transformations", {}).get("text")
                                else message.text
                            )
                            clean_text = transformed_text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                            adjusted_entities = await adjust_entities(
                                message.text, clean_text, entities
                            )
                            logger.info(
                                f"Texto transformado: '{transformed_text}', Entidades ajustadas: {adjusted_entities}"
                            )
                            if adjusted_entities:
                                for entity in adjusted_entities:
                                    logger.info(
                                        f"Entidade ajustada: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                    )
                            sent_message = await client.send_message(
                                int(dest_id),
                                clean_text,
                                formatting_entities=adjusted_entities if adjusted_entities else None,
                                parse_mode=None,
                                reply_to=message.reply_to_msg_id
                                if config.get("process_reply", False)
                                else None,
                            )
                            logger.info(
                                f"Texto enviado para {dest_id} via {redir_id} - Texto enviado: '{clean_text}', Entidades: {adjusted_entities}"
                            )

                    elif message.media:
                        caption = None
                        entities = message.entities if hasattr(message, "entities") else None
                        if message.text:
                            logger.info(
                                f"Legenda original da mídia: '{message.text}', Entidades: {entities}"
                            )
                            clean_caption = message.text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                            if is_premium or (
                                entities and not config.get("transformations", {}).get("text")
                            ):
                                if entities:
                                    for entity in entities:
                                        logger.info(
                                            f"Entidade da legenda: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                        )
                                adjusted_entities = await adjust_entities(
                                    message.text, clean_caption, entities
                                )
                                caption = clean_caption
                                entities = adjusted_entities
                                if adjusted_entities:
                                    for entity in adjusted_entities:
                                        logger.info(
                                            f"Entidade ajustada da legenda: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                        )
                            else:
                                transformed_caption = (
                                    await apply_text_transformations(
                                        message.text,
                                        config.get("transformations", {}).get("text", {}),
                                    )
                                    if config.get("transformations", {}).get("text")
                                    else message.text
                                )
                                clean_caption = transformed_caption.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                                adjusted_entities = await adjust_entities(
                                    message.text, clean_caption, entities
                                )
                                caption = clean_caption
                                entities = adjusted_entities
                                logger.info(
                                    f"Legenda transformada: '{transformed_caption}', Entidades ajustadas: {adjusted_entities}"
                                )
                                if adjusted_entities:
                                    for entity in adjusted_entities:
                                        logger.info(
                                            f"Entidade ajustada da legenda: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                        )

                        if hasattr(message.media, "photo") and config.get("transformations", {}).get(
                            "watermark"
                        ):
                            try:
                                image_bytes = await client.download_media(message.media, bytes)
                                watermarked_image = await add_watermark_to_image(
                                    image_bytes, config["transformations"]["watermark"]
                                )
                                try:
                                    sent_message = await client.send_file(
                                        int(dest_id),
                                        file=watermarked_image,
                                        caption=caption,
                                        formatting_entities=entities if entities else None,
                                        parse_mode=None,
                                        reply_to=message.reply_to_msg_id
                                        if config.get("process_reply", False)
                                        else None,
                                    )
                                    logger.info(
                                        f"Imagem com marca d'água e legenda enviada para {dest_id} via {redir_id}"
                                    )
                                except Exception as e:
                                    logger.error(f"Erro ao enviar imagem com legenda: {e}")
                                    sent_message = await client.send_file(
                                        int(dest_id),
                                        file=watermarked_image,
                                        caption=caption,
                                        parse_mode=None,
                                        reply_to=message.reply_to_msg_id
                                        if config.get("process_reply", False)
                                        else None,
                                    )
                                    logger.info(
                                        f"Imagem com marca d'água enviada (sem legenda formatada) para {dest_id} via {redir_id}"
                                    )
                            except Exception as e:
                                logger.error(f"Erro ao aplicar marca d'água: {e}")
                                sent_message = await client.send_file(
                                    int(dest_id),
                                    file=message.media,
                                    caption=caption,
                                    formatting_entities=entities if entities else None,
                                    parse_mode=None,
                                    reply_to=message.reply_to_msg_id
                                    if config.get("process_reply", False)
                                    else None,
                                )
                        else:
                            try:
                                sent_message = await client.send_file(
                                    int(dest_id),
                                    file=message.media,
                                    caption=caption,
                                    formatting_entities=entities if entities else None,
                                    parse_mode=None,
                                    reply_to=message.reply_to_msg_id
                                    if config.get("process_reply", False)
                                    else None,
                                )
                            except Exception as e:
                                logger.error(f"Erro ao enviar mídia com legenda: {e}")
                                sent_message = await client.send_file(
                                    int(dest_id),
                                    file=message.media,
                                    caption=caption,
                                    parse_mode=None,
                                    reply_to=message.reply_to_msg_id
                                    if config.get("process_reply", False)
                                    else None,
                                )

                        if hasattr(message.media, "photo"):
                            logger.info(f"Foto enviada para {dest_id} via {redir_id}")
                        elif hasattr(message.media, "document"):
                            doc = message.media.document
                            if any(
                                attr.__class__.__name__ == "DocumentAttributeSticker"
                                for attr in doc.attributes
                            ):
                                logger.info(f"Sticker enviado para {dest_id} via {redir_id}")
                            elif any(
                                attr.__class__.__name__ == "DocumentAttributeVideo"
                                for attr in doc.attributes
                            ):
                                logger.info(f"Vídeo enviado para {dest_id} via {redir_id}")
                            elif any(
                                attr.__class__.__name__ == "DocumentAttributeAudio"
                                for attr in doc.attributes
                            ):
                                logger.info(f"Áudio enviado para {dest_id} via {redir_id}")
                            else:
                                logger.info(f"Documento enviado para {dest_id} via {redir_id}")
                        else:
                            logger.info(f"Mídia enviada para {dest_id} via {redir_id}")

                    redirected_messages[chat_id][message.id] = redirected_messages[chat_id].get(
                        message.id, {}
                    )
                    redirected_messages[chat_id][message.id][dest_id] = sent_message.id

                except Exception as e:
                    logger.error(f"Erro ao enviar mensagem para {dest_id}: {e}")

    @client.on(events.MessageDeleted)
    async def handle_deleted_message(event):
        logger.info(f"Mensagem deletada detectada nos chats: {event.deleted_ids}")
        chat_id = str(event.chat_id)

        me = await client.get_me()
        phone = me.phone

        redirections = storage.get_redirections(phone)
        if not redirections or chat_id not in redirected_messages:
            return

        deletions = []
        for msg_id in event.deleted_ids:
            if msg_id in redirected_messages.get(chat_id, {}):
                deletions.append((msg_id, redirected_messages[chat_id][msg_id].copy()))

        for redir_id, config in redirections.items():
            if chat_id not in config["sources"]:
                continue

            for msg_id, destinations in deletions:
                for dest_id, sent_msg_id in destinations.items():
                    try:
                        await client.delete_messages(int(dest_id), [sent_msg_id])
                        logger.info(
                            f"Mensagem {sent_msg_id} deletada em {dest_id} devido à exclusão em {chat_id}"
                        )
                    except Exception as e:
                        logger.error(f"Erro ao deletar mensagem {sent_msg_id} em {dest_id}: {e}")
                if msg_id in redirected_messages.get(chat_id, {}):
                    del redirected_messages[chat_id][msg_id]

    @client.on(events.MessageEdited)
    async def handle_edited_message(event):
        logger.info(
            f"Mensagem editada detectada no chat_id: {event.chat_id}, msg_id: {event.message.id}"
        )
        chat_id = str(event.chat_id)

        me = await client.get_me()
        phone = me.phone

        redirections = storage.get_redirections(phone)
        if not redirections or chat_id not in redirected_messages:
            return

        message = event.message
        grouped_id = getattr(message, "grouped_id", None)

        is_premium = has_premium_features(message)
        entities = message.entities if hasattr(message, "entities") else None

        for redir_id, config in redirections.items():
            if chat_id not in config["sources"]:
                continue

            if message.id in redirected_messages.get(chat_id, {}):
                for dest_id, sent_msg_id in redirected_messages[chat_id][message.id].items():
                    try:
                        if grouped_id:
                            album_messages = []
                            album_sent_ids = []
                            for src_msg_id, destinations in redirected_messages[chat_id].items():
                                if dest_id in destinations:
                                    try:
                                        src_msg = await client.get_messages(
                                            int(chat_id), ids=src_msg_id
                                        )
                                        if src_msg and getattr(src_msg, "grouped_id", None) == grouped_id:
                                            album_messages.append(src_msg)
                                            album_sent_ids.append(destinations[dest_id])
                                    except Exception as e:
                                        logger.error(
                                            f"Erro ao recuperar mensagem original {src_msg_id}: {e}"
                                        )

                            if album_messages:
                                files = []
                                caption = None
                                entities = None
                                if message.text:
                                    logger.info(
                                        f"Legenda original do álbum editado: '{message.text}', Entidades: {entities}"
                                    )
                                    clean_caption = message.text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                                    if is_premium or (
                                        entities
                                        and not config.get("transformations", {}).get("text")
                                    ):
                                        if entities:
                                            for entity in entities:
                                                logger.info(
                                                    f"Entidade da legenda do álbum editado: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                                )
                                        adjusted_entities = await adjust_entities(
                                            message.text, clean_caption, entities
                                        )
                                        caption = clean_caption
                                        entities = adjusted_entities
                                        if adjusted_entities:
                                            for entity in adjusted_entities:
                                                logger.info(
                                                    f"Entidade ajustada da legenda do álbum editado: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                                )
                                    else:
                                        transformed_caption = (
                                            await apply_text_transformations(
                                                message.text,
                                                config.get("transformations", {}).get("text", {}),
                                            )
                                            if config.get("transformations", {}).get("text")
                                            else message.text
                                        )
                                        clean_caption = transformed_caption.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                                        adjusted_entities = await adjust_entities(
                                            message.text, clean_caption, entities
                                        )
                                        caption = clean_caption
                                        entities = adjusted_entities
                                        logger.info(
                                            f"Legenda transformada do álbum: '{transformed_caption}', Entidades ajustadas: {adjusted_entities}"
                                        )
                                        if adjusted_entities:
                                            for entity in adjusted_entities:
                                                logger.info(
                                                    f"Entidade ajustada da legenda do álbum editado: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                                )

                                for msg in album_messages:
                                    if hasattr(msg.media, "photo") and config.get(
                                        "transformations", {}
                                    ).get("watermark"):
                                        try:
                                            image_bytes = await client.download_media(
                                                msg.media, bytes
                                            )
                                            watermarked_image = await add_watermark_to_image(
                                                image_bytes, config["transformations"]["watermark"]
                                            )
                                            files.append(watermarked_image)
                                            logger.info(
                                                f"Marca d'água aplicada a imagem em álbum editado"
                                            )
                                        except Exception as e:
                                            logger.error(
                                                f"Erro ao aplicar marca d'água em álbum editado: {e}"
                                            )
                                            files.append(msg.media)
                                    else:
                                        files.append(msg.media)

                                try:
                                    new_sent_messages = await client.send_file(
                                        int(dest_id),
                                        file=files,
                                        caption=caption,
                                        formatting_entities=entities if entities else None,
                                        parse_mode=None,
                                        album=True,
                                    )
                                except Exception as e:
                                    logger.error(f"Erro ao reenviar álbum editado: {e}")
                                    new_sent_messages = await client.send_file(
                                        int(dest_id),
                                        file=files,
                                        caption=caption,
                                        parse_mode=None,
                                        album=True,
                                    )

                                await client.delete_messages(int(dest_id), album_sent_ids)
                                for idx, src_msg in enumerate(album_messages):
                                    if isinstance(new_sent_messages, list) and idx < len(
                                        new_sent_messages
                                    ):
                                        redirected_messages[chat_id][src_msg.id][dest_id] = (
                                            new_sent_messages[idx].id
                                        )
                                    else:
                                        redirected_messages[chat_id][src_msg.id][dest_id] = (
                                            new_sent_messages.id
                                        )

                                logger.info(f"Álbum editado reenviado para {dest_id} via {redir_id}")
                                continue

                        if message.text and not message.media:
                            logger.info(
                                f"Texto original editado: '{message.text}', Entidades: {entities}"
                            )
                            clean_text = message.text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                            if is_premium or (
                                entities and not config.get("transformations", {}).get("text")
                            ):
                                if entities:
                                    for entity in entities:
                                        logger.info(
                                            f"Entidade do texto editado: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                        )
                                adjusted_entities = await adjust_entities(
                                    message.text, clean_text, entities
                                )
                                if adjusted_entities:
                                    for entity in adjusted_entities:
                                        logger.info(
                                            f"Entidade ajustada do texto editado: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                        )
                                await client.delete_messages(int(dest_id), [sent_msg_id])
                                try:
                                    new_sent_message = await client.send_message(
                                        int(dest_id),
                                        clean_text,
                                        formatting_entities=adjusted_entities
                                        if adjusted_entities
                                        else None,
                                        parse_mode=None,
                                        reply_to=None,
                                    )
                                    redirected_messages[chat_id][message.id][dest_id] = (
                                        new_sent_message.id
                                    )
                                    logger.info(
                                        f"Mensagem premium ou formatada recriada em {dest_id} - Texto enviado: '{clean_text}', Entidades: {adjusted_entities}"
                                    )
                                except Exception as e:
                                    logger.error(f"Erro ao recriar mensagem com entidades: {e}")
                                    new_sent_message = await client.send_message(
                                        int(dest_id),
                                        clean_text,
                                        parse_mode=None,
                                        reply_to=None,
                                    )
                                    redirected_messages[chat_id][message.id][dest_id] = (
                                        new_sent_message.id
                                    )
                                    logger.info(
                                        f"Mensagem recriada como texto simples em {dest_id} - Texto enviado: '{clean_text}'"
                                    )
                            else:
                                transformed_text = (
                                    await apply_text_transformations(
                                        message.text,
                                        config.get("transformations", {}).get("text", {}),
                                    )
                                    if config.get("transformations", {}).get("text")
                                    else message.text
                                )
                                clean_text = transformed_text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                                adjusted_entities = await adjust_entities(
                                    message.text, clean_text, entities
                                )
                                logger.info(
                                    f"Texto transformado editado: '{transformed_text}', Entidades ajustadas: {adjusted_entities}"
                                )
                                if adjusted_entities:
                                    for entity in adjusted_entities:
                                        logger.info(
                                            f"Entidade ajustada do texto editado: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                        )
                                await client.edit_message(
                                    int(dest_id),
                                    sent_msg_id,
                                    clean_text,
                                    formatting_entities=adjusted_entities if adjusted_entities else None,
                                )
                                logger.info(
                                    f"Mensagem {sent_msg_id} editada em {dest_id} - Texto enviado: '{clean_text}', Entidades: {adjusted_entities}"
                                )

                        elif message.media:
                            caption = None
                            entities = message.entities if hasattr(message, "entities") else None
                            if message.text:
                                logger.info(
                                    f"Legenda original da mídia editada: '{message.text}', Entidades: {entities}"
                                )
                                clean_caption = message.text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                                if is_premium or (
                                    entities and not config.get("transformations", {}).get("text")
                                ):
                                    if entities:
                                        for entity in entities:
                                            logger.info(
                                                f"Entidade da legenda da mídia editada: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                            )
                                    adjusted_entities = await adjust_entities(
                                        message.text, clean_caption, entities
                                    )
                                    caption = clean_caption
                                    entities = adjusted_entities
                                    if adjusted_entities:
                                        for entity in adjusted_entities:
                                            logger.info(
                                                f"Entidade ajustada da legenda da mídia editada: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                            )
                                else:
                                    transformed_caption = (
                                        await apply_text_transformations(
                                            message.text,
                                            config.get("transformations", {}).get("text", {}),
                                        )
                                        if config.get("transformations", {}).get("text")
                                        else message.text
                                    )
                                    clean_caption = transformed_caption.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                                    adjusted_entities = await adjust_entities(
                                        message.text, clean_caption, entities
                                    )
                                    caption = clean_caption
                                    entities = adjusted_entities
                                    logger.info(
                                        f"Legenda transformada da mídia: '{transformed_caption}', Entidades ajustadas: {adjusted_entities}"
                                    )
                                    if adjusted_entities:
                                        for entity in adjusted_entities:
                                            logger.info(
                                                f"Entidade ajustada da legenda da mídia editada: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                            )

                            if hasattr(message.media, "photo") and config.get(
                                "transformations", {}
                            ).get("watermark"):
                                try:
                                    image_bytes = await client.download_media(message.media, bytes)
                                    watermarked_image = await add_watermark_to_image(
                                        image_bytes, config["transformations"]["watermark"]
                                    )
                                    try:
                                        new_sent_message = await client.send_file(
                                            int(dest_id),
                                            file=watermarked_image,
                                            caption=caption,
                                            formatting_entities=entities if entities else None,
                                            parse_mode=None,
                                        )
                                        logger.info(
                                            f"Imagem editada com marca d'água reenviada para {dest_id}"
                                        )
                                    except Exception as e:
                                        logger.error(f"Erro ao reenviar imagem editada com legenda: {e}")
                                        new_sent_message = await client.send_file(
                                            int(dest_id),
                                            file=watermarked_image,
                                            caption=caption,
                                            parse_mode=None,
                                        )
                                        logger.info(
                                            f"Imagem editada com marca d'água reenviada (sem legenda formatada) para {dest_id}"
                                        )
                                except Exception as e:
                                    logger.error(f"Erro ao aplicar marca d'água em imagem editada: {e}")
                                    new_sent_message = await client.send_file(
                                        int(dest_id),
                                        file=message.media,
                                        caption=caption,
                                        formatting_entities=entities if entities else None,
                                        parse_mode=None,
                                    )
                            else:
                                try:
                                    new_sent_message = await client.send_file(
                                        int(dest_id),
                                        file=message.media,
                                        caption=caption,
                                        formatting_entities=entities if entities else None,
                                        parse_mode=None,
                                    )
                                except Exception as e:
                                    logger.error(f"Erro ao reenviar mídia editada com legenda: {e}")
                                    new_sent_message = await client.send_file(
                                        int(dest_id),
                                        file=message.media,
                                        caption=caption,
                                        parse_mode=None,
                                    )

                            await client.delete_messages(int(dest_id), [sent_msg_id])
                            redirected_messages[chat_id][message.id][dest_id] = new_sent_message.id
                            logger.info(
                                f"Mídia editada reenviada para {dest_id} como {new_sent_message.id} via {redir_id}"
                            )

                    except Exception as e:
                        logger.error(f"Erro ao editar mensagem {sent_msg_id} em {dest_id}: {e}")

    logger.info("Manipuladores de mensagens configurados com sucesso")