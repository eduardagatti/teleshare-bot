# handlers/messages.py
import logging
import copy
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

# Função auxiliar para contar tamanho em UTF-16 (padrão do Telegram)
def len_utf16(text):
    return len(text.encode('utf-16-le')) // 2

async def apply_text_transformations(text, entities, transformations):
    """
    Aplica transformações ao texto e AJUSTA as entidades (formatação) para
    que elas continuem na posição correta após a mudança do texto.
    """
    if not text or not transformations:
        return text, entities

    result_text = text
    # Copia as entidades para não modificar a mensagem original em memória
    result_entities = copy.deepcopy(entities) if entities else []

    # 1. Substituições (Replacements)
    # Nota: Substituições complexas podem desalinhar entidades se mudarem o tamanho do texto.
    # Esta implementação foca principalmente em manter offsets para formatação (prefixo/sufixo).
    if "replacements" in transformations:
        for old, new in transformations["replacements"]:
            # Se a substituição altera o tamanho do texto, idealmente deveríamos recalcular tudo.
            # Como é complexo rastrear cada ocorrência e qual entidade ela afeta, 
            # aqui aplicamos apenas a troca de texto. CUIDADO com replacements que mudam tamanho.
            result_text = result_text.replace(old, new)

    # 2. Formato (Template/Header/Footer) - AQUI é onde a maioria dos bugs ocorre
    if "format" in transformations:
        template = transformations["format"]
        if "[[Message.Text]]" in template:
            # Separa o que vem antes (prefixo) e depois (sufixo)
            parts = template.split("[[Message.Text]]")
            prefix = parts[0]
            
            # Calcula o tamanho do prefixo em UTF-16 para ajustar os offsets
            shift_amount = len_utf16(prefix)
            
            # Aplica o novo texto
            result_text = template.replace("[[Message.Text]]", result_text)
            
            # Ajusta TODAS as entidades deslocando-as para a direita
            if result_entities:
                for ent in result_entities:
                    ent.offset += shift_amount
        else:
            # Se o template não tem a variável, substitui tudo (perde formatação original)
            result_text = template
            result_entities = []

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
                                # Processa texto E entidades juntos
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

                        sent = await client.send_file(
                            int(dest_id),
                            file=files,
                            caption=caption,
                            formatting_entities=caption_entities, # Entidades corrigidas
                            parse_mode=None, # Importante: None para usar as entidades manuais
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
                    # Aplica transformação de texto E entidades
                    # Se não houver transformação, retorna o original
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

                    # Envio correto
                    if message.media:
                        sent_message = await client.send_file(
                            int(dest_id),
                            file=file,
                            caption=target_text if target_text else None,
                            formatting_entities=target_entities, # Entidades ajustadas
                            parse_mode=None,
                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                        )
                    else:
                        sent_message = await client.send_message(
                            int(dest_id),
                            target_text or "",
                            formatting_entities=target_entities, # Entidades ajustadas
                            parse_mode=None,
                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                        )

                    # Registro para delete/edit
                    redirected_messages[chat_id][message.id] = redirected_messages[chat_id].get(message.id, {})
                    redirected_messages[chat_id][message.id][dest_id] = sent_message.id

                except Exception as e:
                    logger.error(f"Erro ao enviar mensagem para {dest_id}: {e}")

    # Delete e Edit reutilizam a mesma lógica perfeita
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