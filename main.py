# main.py
import asyncio
import logging
import os
from dotenv import load_dotenv
from pyrogram import Client, idle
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

async def main():
    """Função principal para iniciar o TeleShare"""
    # Carregar variáveis de ambiente do arquivo .env
    load_dotenv()
    
    API_ID = os.getenv("API_ID")
    API_HASH = os.getenv("API_HASH")
    BOT_TOKEN = os.getenv("BOT_TOKEN")
    
    if not all([API_ID, API_HASH, BOT_TOKEN]):
        logger.error("Variáveis de ambiente API_ID, API_HASH ou BOT_TOKEN não definidas no arquivo .env")
        return
    
    # Inicializar armazenamento
    storage = Storage("redirections.json", "users.json")
    
    # Criar o cliente do bot
    bot = Client(
        "teleshare_bot",
        api_id=API_ID,
        api_hash=API_HASH,
        bot_token=BOT_TOKEN
    )
    
    # Inicializar a classe TeleShare para gerenciar clientes de usuários
    teleshare = TeleShare(API_ID, API_HASH)
    teleshare.set_storage(storage)  # Vincular o storage ao teleshare
    
    # Vincular a instância de teleshare ao bot para acesso nos handlers
    bot.teleshare = teleshare
    
    try:
        # Iniciar o bot
        await bot.start()
        logger.info("Bot iniciado com sucesso")
        
        # Configurar manipuladores de comandos
        await setup_command_handlers(bot, storage, teleshare)
        
        # Manter o bot rodando
        await idle()
        
    except Exception as e:
        logger.error(f"Erro ao iniciar o bot: {e}")
    finally:
        # Parar o bot e todos os clientes de usuários
        await bot.stop()
        await teleshare.stop_all_clients()  # Usar o método existente do TeleShare
        logger.info("Bot finalizado")

if __name__ == "__main__":
    asyncio.run(main())