# handlers/messages.py
import logging
import io
import os
from pyrogram import Client, filters
from pyrogram.types import Message
from utils.filters import should_filter_message, filter_by_keyword
from utils.transformations import apply_text_transformations, apply_image_transformations

logger = logging.getLogger(__name__)

async def setup_message_handlers(client: Client, storage):
    """Configura os manipuladores de mensagens para redirecionamento"""
    # Obter todos os chats de origem de todos os redirecionamentos para este cliente
    all_source_ids = set()
    phone = None
    for p, c in client.teleshare.clients.items():
        if c == client:
            phone = p
            break
    if phone:
        for redir_id, config in storage.get_redirections(phone).items():
            all_source_ids.update([int(chat_id) for chat_id in config.get("sources", [])])

    if not all_source_ids:
        logger.warning(f"Nenhum chat de origem configurado para o cliente {phone}")
        return

    @client.on_message(filters.chat(list(all_source_ids)))
    async def handle_new_message(client: Client, message: Message):
        """Processa novas mensagens e as redireciona conforme configurado"""
        try:
            # Ajustar o chat_id para formato compatível (canais/megagrupos)
            chat_id_str = str(message.chat.id)
            if message.chat.type in ["channel", "supergroup"] and not chat_id_str.startswith("-100"):
                chat_id_str = f"-100{chat_id_str}"

            # Identificar o número de telefone associado ao cliente
            phone = None
            for p, c in client.teleshare.clients.items():
                if c == client:
                    phone = p
                    break
            if not phone:
                logger.error("Cliente não associado a nenhum número de telefone")
                return

            redirections = storage.get_redirections(phone)
            if not redirections:
                logger.debug(f"Nenhum redirecionamento configurado para {phone}")
                return

            for redirection_id, config in redirections.items():
                if not config.get("active", True):
                    logger.debug(f"Redirecionamento '{redirection_id}' está inativo")
                    continue

                # Verificar se o chat de origem está nas fontes configuradas
                if chat_id_str not in config["sources"]:
                    continue

                # Aplicar filtros de tipo de mensagem
                if await should_filter_message(message, config.get("filters", {})):
                    logger.debug(f"Mensagem de {chat_id_str} filtrada por tipo em '{redirection_id}'")
                    continue

                # Aplicar filtros de palavras-chave (whitelist/blacklist)
                whitelist = config.get("whitelist", [])
                blacklist = config.get("blacklist", [])
                if await filter_by_keyword(message, whitelist, blacklist):
                    logger.debug(f"Mensagem de {chat_id_str} filtrada por palavra-chave em '{redirection_id}'")
                    continue

                # Preparar texto e entidades (suporte a emojis premium)
                text = message.text or message.caption or ""
                
                # Obtém as entidades diretamente da mensagem
                entities = None
                if message.text and message.entities:
                    entities = message.entities
                elif message.caption and message.caption_entities:
                    entities = message.caption_entities

                # Aplicar transformações de texto, se configuradas
                transformations = config.get("transformations", {})
                if transformations.get("text") and text:
                    text = await apply_text_transformations(text, transformations["text"])

                # Processar mídia (foto, vídeo, etc.) com transformações, se aplicável
                media = None
                media_type = None
                temp_file = None
                
                try:
                    if message.photo:
                        media_type = "photo"
                        temp_file = await client.download_media(message.photo)
                        if "watermark" in transformations:
                            temp_file = apply_image_transformations(temp_file, transformations["watermark"])
                        with open(temp_file, 'rb') as f:
                            media = io.BytesIO(f.read())
                        media.name = "photo.jpg"
                    elif message.video:
                        media_type = "video"
                        media = await client.download_media(message.video)
                    elif message.audio:
                        media_type = "audio"
                        media = await client.download_media(message.audio)
                    elif message.document:
                        media_type = "document"
                        media = await client.download_media(message.document)
                    elif message.sticker:
                        media_type = "sticker"
                        media = await client.download_media(message.sticker)
                    elif message.animation:
                        media_type = "animation"
                        media = await client.download_media(message.animation)
                    elif message.voice:
                        media_type = "voice"
                        media = await client.download_media(message.voice)

                    # Enviar mensagem para todos os destinos configurados
                    for dest_id in config["destinations"]:
                        try:
                            if media:
                                if media_type == "photo":
                                    await client.send_photo(
                                        chat_id=dest_id,
                                        photo=media,
                                        caption=text if text else None,
                                        caption_entities=entities if text and entities else None,
                                        disable_notification=True
                                    )
                                elif media_type == "video":
                                    await client.send_video(
                                        chat_id=dest_id,
                                        video=media,
                                        caption=text if text else None,
                                        caption_entities=entities if text and entities else None,
                                        disable_notification=True
                                    )
                                elif media_type == "audio":
                                    await client.send_audio(
                                        chat_id=dest_id,
                                        audio=media,
                                        caption=text if text else None,
                                        caption_entities=entities if text and entities else None,
                                        disable_notification=True
                                    )
                                elif media_type == "document":
                                    await client.send_document(
                                        chat_id=dest_id,
                                        document=media,
                                        caption=text if text else None,
                                        caption_entities=entities if text and entities else None,
                                        disable_notification=True
                                    )
                                elif media_type == "sticker":
                                    await client.send_sticker(
                                        chat_id=dest_id,
                                        sticker=media,
                                        disable_notification=True
                                    )
                                elif media_type == "animation":
                                    await client.send_animation(
                                        chat_id=dest_id,
                                        animation=media,
                                        caption=text if text else None,
                                        caption_entities=entities if text and entities else None,
                                        disable_notification=True
                                    )
                                elif media_type == "voice":
                                    await client.send_voice(
                                        chat_id=dest_id,
                                        voice=media,
                                        caption=text if text else None,
                                        caption_entities=entities if text and entities else None,
                                        disable_notification=True
                                    )
                            elif text:
                                await client.send_message(
                                    chat_id=dest_id,
                                    text=text,
                                    entities=entities,
                                    disable_web_page_preview=True,
                                    disable_notification=True
                                )
                            logger.info(f"Mensagem redirecionada de {chat_id_str} para {dest_id} em '{redirection_id}'")
                        except Exception as e:
                            logger.error(f"Erro ao redirecionar para {dest_id} em '{redirection_id}': {e}")

                finally:
                    # Limpar recursos
                    if media and hasattr(media, "close"):
                        media.close()
                    if temp_file and os.path.exists(temp_file):
                        try:
                            os.remove(temp_file)
                        except Exception as e:
                            logger.error(f"Erro ao remover arquivo temporário {temp_file}: {e}")
        except Exception as e:
            logger.error(f"Erro geral ao processar mensagem: {e}")