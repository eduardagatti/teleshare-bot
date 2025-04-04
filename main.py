# main.py
import asyncio
import logging
import os
import signal
from dotenv import load_dotenv
from telethon import TelegramClient
from utils.storage import Storage
from handlers.commands import setup_command_handlers
from teleshare import TeleShare

# Configuração de logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler("teleshare.log"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Manipulador para sinais (SIGTERM, etc.)
def signal_handler(sig, frame):
    logger.info(f"Stop signal received ({signal.Signals(sig).name}). Exiting...")
    # O asyncio.get_event_loop().stop() será chamado no finally do main()
    raise KeyboardInterrupt()

async def main():
    """Função principal para iniciar o TeleShare"""
    # Registrar handlers de sinais
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    
    # Carregar variáveis de ambiente do arquivo .env
    load_dotenv()
    
    API_ID = os.getenv("API_ID")
    API_HASH = os.getenv("API_HASH")
    BOT_TOKEN = os.getenv("BOT_TOKEN")
    
    if not all([API_ID, API_HASH, BOT_TOKEN]):
        logger.error("Variáveis de ambiente API_ID, API_HASH ou BOT_TOKEN não definidas no arquivo .env")
        return
    
    # Inicializar armazenamento
    data_dir = "data"
    sessions_dir = "sessions"
    os.makedirs(data_dir, exist_ok=True)
    os.makedirs(sessions_dir, exist_ok=True)
    
    redirections_file = os.path.join(data_dir, "redirections.json")
    users_file = os.path.join(data_dir, "users.json")
    
    storage = Storage(redirections_file, users_file)
    
    # Criar o cliente do bot
    bot = TelegramClient(
        os.path.join(sessions_dir, "bot"),
        API_ID,
        API_HASH
    )
    
    # Inicializar a classe TeleShare para gerenciar clientes de usuários
    teleshare = TeleShare(API_ID, API_HASH)
    teleshare.set_storage(storage)
    
    # Vincular a instância de teleshare ao bot para acesso nos handlers
    bot.teleshare = teleshare
    
    bot_started = False  # Flag para rastrear se o bot foi iniciado
    
    try:
        # Iniciar o bot
        await bot.start(bot_token=BOT_TOKEN)
        logger.info("Bot iniciado com sucesso")
        bot_started = True
        
        # Configurar manipuladores de comandos
        await setup_command_handlers(bot, storage, teleshare)
        
        # Manter o bot rodando
        await bot.run_until_disconnected()
        
    except Exception as e:
        logger.error(f"Erro ao iniciar o bot: {e}")
    finally:
        # Parar o bot apenas se ele foi iniciado
        if bot_started:
            try:
                await bot.disconnect()
                logger.info("Bot parado com sucesso")
            except Exception as e:
                logger.error(f"Erro ao parar o bot: {e}")
        await teleshare.stop_all_clients()
        logger.info("Bot finalizado")

if __name__ == "__main__":
    loop = asyncio.get_event_loop()
    try:
        loop.run_until_complete(main())
    except (KeyboardInterrupt, SystemExit):
        # Interrupção pelo usuário ou sistema
        pass
    finally:
        loop.close()