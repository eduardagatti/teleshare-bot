import asyncio
import logging
import os
import psutil
import time
from config import API_ID, API_HASH, BOT_TOKEN, REDIRECTIONS_FILE, USERS_FILE, SESSIONS_DIR, DATABASE_URL
from teleshare import TeleShare
from telethon import TelegramClient
from handlers.commands import setup_command_handlers
from handlers.messages import setup_message_handlers
from painel.servidor import Painel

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

def test_db_connection():
    try:
        db_url = DATABASE_URL
        if not db_url:
            logger.error("DATABASE_URL não encontrada.")
            return False
        import psycopg2
        if db_url.startswith('postgres://'):
            db_url = db_url.replace('postgres://', 'postgresql://', 1)
        conn = psycopg2.connect(db_url, sslmode=os.environ.get('DB_SSLMODE', 'require'))
        cursor = conn.cursor()
        cursor.execute('SELECT 1')
        cursor.fetchone()
        conn.close()
        logger.info("Conexão com o banco de dados PostgreSQL testada com sucesso!")
        return True
    except Exception as e:
        logger.error(f"Erro ao testar conexão com o banco de dados: {e}")
        return False

async def monitor_resources():
    while True:
        try:
            mem = psutil.virtual_memory()
            cpu = psutil.cpu_percent()
            if mem.percent > 90 or cpu > 90:
                logger.warning(f"Recursos altos: Memória {mem.percent}%, CPU {cpu}%")
        except Exception as e:
            logger.error(f"Erro ao monitorar recursos: {e}")
        await asyncio.sleep(300)

async def periodic_backup(teleshare):
    while True:
        try:
            for phone, client in teleshare.clients.items():
                try:
                    session_string = client.session.save()
                    teleshare.session_storage.save_session(phone, session_string)
                except Exception as e:
                    logger.error(f"Erro ao fazer backup da sessão {phone}: {e}")
            teleshare.session_storage.create_backup()
            teleshare.session_storage.backup_redirections(teleshare.storage.redirections)
            logger.info("Backup periódico concluído")
        except Exception as e:
            logger.error(f"Erro no backup periódico: {e}")
        await asyncio.sleep(300)

async def main():
    test_db_connection()
    if not API_ID or not API_HASH:
        logger.error("API_ID e API_HASH são obrigatórios! Configure-os no arquivo .env")
        return
    if not BOT_TOKEN:
        logger.error("BOT_TOKEN é necessário para rodar o bot de controle!")
        return
    bot_client = TelegramClient('bot_session', API_ID, API_HASH)
    await bot_client.start(bot_token=BOT_TOKEN)
    teleshare = TeleShare(API_ID, API_HASH, REDIRECTIONS_FILE, USERS_FILE, SESSIONS_DIR, DATABASE_URL, bot_client)
    backup_redirections = teleshare.session_storage.restore_redirections()
    if backup_redirections:
        logger.info("Restaurando redirecionamentos do PostgreSQL...")
        teleshare.storage.redirections = backup_redirections
        teleshare.storage.save_data()
    await setup_command_handlers(bot_client, teleshare.storage, teleshare)
    logger.info(f"Bot TeleShare iniciado com token: {BOT_TOKEN.split(':')[0]}")
    await teleshare.backup_all_data()
    logger.info("Backup inicial realizado")
    painel = Painel(teleshare)
    await painel.abrir()
    try:
        await asyncio.gather(
            teleshare.run(),
            bot_client.run_until_disconnected(),
            monitor_resources(),
            periodic_backup(teleshare),
            painel.rodar()
        )
    except Exception as e:
        logger.error(f"Erro na execução principal: {e}")
    finally:
        await painel.fechar()
    await asyncio.sleep(5)
    return await main()

if __name__ == "__main__":
    asyncio.run(main())