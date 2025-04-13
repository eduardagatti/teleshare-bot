import asyncio
import logging
import psutil
from config import API_ID, API_HASH, BOT_TOKEN, REDIRECTIONS_FILE, USERS_FILE, SESSIONS_DIR
from teleshare import TeleShare
from telethon import TelegramClient
from handlers.commands import setup_command_handlers
from handlers.messages import setup_message_handlers

# Configuração de logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    filename='teleshare.log',
    filemode='a'
)
console = logging.StreamHandler()
console.setLevel(logging.INFO)
formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
console.setFormatter(formatter)
logging.getLogger('').addHandler(console)

logger = logging.getLogger(__name__)

async def monitor_resources():
    """Monitora uso de memória e CPU"""
    while True:
        try:
            mem = psutil.virtual_memory()
            cpu = psutil.cpu_percent()
            if mem.percent > 90 or cpu > 90:
                logger.warning(f"Recursos altos: Memória {mem.percent}%, CPU {cpu}%")
        except Exception as e:
            logger.error(f"Erro ao monitorar recursos: {e}")
        await asyncio.sleep(300)  # Verifica a cada 5 minutos

async def main():
    # Verifica se as configurações necessárias estão presentes
    if not API_ID or not API_HASH:
        logger.error("API_ID e API_HASH são obrigatórios! Configure-os no arquivo .env")
        return
    
    if not BOT_TOKEN:
        logger.error("BOT_TOKEN é necessário para rodar o bot de controle!")
        return
    
    # Cria o cliente do bot usando o BOT_TOKEN
    bot_client = TelegramClient('bot_session', API_ID, API_HASH)
    await bot_client.start(bot_token=BOT_TOKEN)
    
    # Inicializa o TeleShare para gerenciar contas de usuário, passando o bot_client
    teleshare = TeleShare(API_ID, API_HASH, REDIRECTIONS_FILE, USERS_FILE, SESSIONS_DIR, bot_client)
    
    # Configura os manipuladores de comando no bot_client, passando o teleshare
    await setup_command_handlers(bot_client, teleshare.storage, teleshare)
    
    logger.info(f"Bot TeleShare iniciado com token: {BOT_TOKEN[:10]}...")
    
    # Executa o bot, o TeleShare e o monitoramento de recursos simultaneamente
    await asyncio.gather(
        teleshare.run(),  # Gerencia clientes de usuário
        bot_client.run_until_disconnected(),  # Responde como bot
        monitor_resources()  # Monitora uso de recursos
    )

if __name__ == "__main__":
    asyncio.run(main())