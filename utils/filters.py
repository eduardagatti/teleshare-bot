# utils/filters.py
async def should_filter_message(message, filters):
    """
    Verifica se a mensagem deve ser filtrada com base nas configurações
    Retorna True se a mensagem deve ser ignorada
    """
    # Se o filtro estiver ativo (True) e a mensagem tiver esse atributo, deve ser filtrada
    if filters.get("text", False) and message.text:
        return True
    if filters.get("photo", False) and hasattr(message.media, 'photo'):
        return True
    if filters.get("video", False) and hasattr(message.media, 'document') and getattr(message.media.document, 'mime_type', '').startswith('video/'):
        return True
    if filters.get("audio", False) and hasattr(message.media, 'document') and getattr(message.media.document, 'mime_type', '').startswith('audio/'):
        return True
    if filters.get("document", False) and hasattr(message.media, 'document') and not any([
        getattr(message.media.document, 'mime_type', '').startswith(t) for t in ['video/', 'audio/', 'image/']
    ]):
        return True
    if filters.get("sticker", False) and message.sticker:
        return True
    if filters.get("animation", False) and message.gif:
        return True
    if filters.get("voice", False) and message.voice:
        return True
    if filters.get("forward", False) and message.forward:
        return True
    if filters.get("reply", False) and message.reply_to:
        return True
    return False

async def filter_by_keyword(message, whitelist=None, blacklist=None):
    """
    Filtra mensagens por palavras-chave
    Retorna True se a mensagem deve ser ignorada
    """
    if not message.text and not message.caption:
        return False
    
    text = message.text or message.caption
    
    # Se whitelist estiver definida, verifica se pelo menos uma palavra da whitelist está na mensagem
    if whitelist and len(whitelist) > 0:
        for word in whitelist:
            if word.lower() in text.lower():
                return False  # Não filtra se encontrar uma palavra da whitelist
        return True  # Filtra se não encontrar nenhuma palavra da whitelist
    
    # Se blacklist estiver definida, verifica se alguma palavra da blacklist está na mensagem
    if blacklist and len(blacklist) > 0:
        for word in blacklist:
            if word.lower() in text.lower():
                return True  # Filtra se encontrar uma palavra da blacklist
    
    return False

def validate_phone_number(phone):
    """Valida se o número de telefone está em formato internacional adequado"""
    # Remove caracteres não numéricos
    phone = ''.join(filter(str.isdigit, str(phone)))
    
    # Verifica se tem pelo menos o código de país (geralmente 1-3 dígitos) e número
    # Os números de telefone internacionais geralmente têm de 7 a 15 dígitos no total
    if len(phone) >= 7 and len(phone) <= 15:
        return phone
    else:
        return None