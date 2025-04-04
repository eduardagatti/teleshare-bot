# main.py
import asyncio
import logging
import os
import signal
from dotenv import load_dotenv
from telethon import TelegramClient
from utils.storage import Storage
from handlers.commands import setup_command_handlers
from handlers.messages import setup_message_handlers  # Adicionado pra configurar mensagens no bot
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
    raise KeyboardInterrupt()

async def main():
    """Função principal para iniciar o TeleShare"""
    logger.info("Iniciando o TeleShare...")  # Log inicial
    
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
    
    logger.info("Variáveis de ambiente carregadas com sucesso")  # Log pra confirmar
    
    # Inicializar armazenamento
    data_dir = "data"
    sessions_dir = "sessions"
    os.makedirs(data_dir, exist_ok=True)
    os.makedirs(sessions_dir, exist_ok=True)
    
    redirections_file = os.path.join(data_dir, "redirections.json")
    users_file = os.path.join(data_dir, "users.json")
    
    storage = Storage(redirections_file, users_file)
    logger.info("Armazenamento inicializado")  # Log pra verificar storage
    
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
    logger.info("TeleShare vinculado ao bot")  # Log pra confirmar vinculação
    
    bot_started = False  # Flag para rastrear se o bot foi iniciado
    
    try:
        # Iniciar o bot
        logger.info("Tentando iniciar o bot com o token...")
        await bot.start(bot_token=BOT_TOKEN)
        logger.info("Bot iniciado com sucesso")
        bot_started = True
        
        # Configurar manipuladores de comandos
        logger.info("Configurando handlers de comandos...")
        await setup_command_handlers(bot, storage, teleshare)
        logger.info("Handlers de comandos configurados")
        
        # Configurar manipuladores de mensagens diretamente no bot
        logger.info("Configurando handlers de mensagens no bot...")
        await setup_message_handlers(bot, storage)
        logger.info("Handlers de mensagens configurados no bot")
        
        # Log pra confirmar que o bot está rodando
        me = await bot.get_me()
        logger.info(f"Bot rodando como @{me.username} (ID: {me.id})")
        
        # Manter o bot rodando
        logger.info("Bot entrando no loop de eventos...")
        await bot.run_until_disconnected()
        logger.info("Bot desconectado do loop de eventos")
        
    except Exception as e:
        logger.error(f"Erro ao iniciar ou rodar o bot: {e}")
    finally:
        # Parar o bot apenas se ele foi iniciado
        if bot_started:
            try:
                logger.info("Desconectando o bot...")
                await bot.disconnect()
                logger.info("Bot parado com sucesso")
            except Exception as e:
                logger.error(f"Erro ao parar o bot: {e}")
        logger.info("Parando todos os clientes do TeleShare...")
        await teleshare.stop_all_clients()
        logger.info("Bot finalizado completamente")

if __name__ == "__main__":
    logger.info("Iniciando o programa principal...")
    asyncio.run(main())  # Substituído por asyncio.run pra evitar DeprecationWarning
    logger.info("Programa principal encerrado")