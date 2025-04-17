import asyncio
import logging
import psutil
import time
from config import API_ID, API_HASH, BOT_TOKEN, REDIRECTIONS_FILE, USERS_FILE, SESSIONS_DIR, DATABASE_URL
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

def test_db_connection():
    """Testa a conexão com o banco de dados PostgreSQL"""
    try:
        db_url = DATABASE_URL
        if not db_url:
            logger.error("DATABASE_URL não encontrada.")
            return False
        
        import psycopg2
        
        # Corrigir URL se necessário
        if db_url.startswith('postgres://'):
            db_url = db_url.replace('postgres://', 'postgresql://', 1)
        
        conn = psycopg2.connect(db_url, sslmode='require')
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

async def periodic_backup(teleshare):
    """Executa backup periódico do banco de dados de sessões e redirecionamentos"""
    while True:
        try:
            # Salvar todas as sessões ativas
            for phone, client in teleshare.clients.items():
                try:
                    session_string = client.session.save()
                    teleshare.session_storage.save_session(phone, session_string)
                except Exception as e:
                    logger.error(f"Erro ao fazer backup da sessão {phone}: {e}")
            
            # Criar backup geral
            teleshare.session_storage.create_backup()
            
            # Backup de redirecionamentos
            teleshare.session_storage.backup_redirections(teleshare.storage.redirections)
            
            logger.info("Backup periódico concluído")
        except Exception as e:
            logger.error(f"Erro no backup periódico: {e}")
        
        await asyncio.sleep(300)  # Backup a cada 5 minutos

async def main():
    # Testar conexão com o banco de dados
    test_db_connection()
    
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
        
    # Inicializa o TeleShare para gerenciar contas de usuário, passando o bot_client e DATABASE_URL
    teleshare = TeleShare(API_ID, API_HASH, REDIRECTIONS_FILE, USERS_FILE, SESSIONS_DIR, DATABASE_URL, bot_client)
    
    # Tentar restaurar redirecionamentos do backup no PostgreSQL
    backup_redirections = teleshare.session_storage.restore_redirections()
    if backup_redirections:
        logger.info(f"Restaurando redirecionamentos do PostgreSQL...")
        teleshare.storage.redirections = backup_redirections
        teleshare.storage.save_data()  # Salvar os redirecionamentos restaurados
        
    # Configura os manipuladores de comando no bot_client, passando o teleshare
    await setup_command_handlers(bot_client, teleshare.storage, teleshare)
        
    logger.info(f"Bot TeleShare iniciado com token: {BOT_TOKEN[:10]}...")
    
    # Fazer um backup inicial
    await teleshare.backup_all_data()
    logger.info("Backup inicial realizado")
        
    # Executa o bot, o TeleShare, backups e o monitoramento de recursos simultaneamente
    # Usando run_until_complete para evitar que o programa termine imediatamente
    try:
        await asyncio.gather(
            teleshare.run(),  # Gerencia clientes de usuário
            bot_client.run_until_disconnected(),  # Responde como bot
            monitor_resources(),  # Monitora uso de recursos
            periodic_backup(teleshare)  # Realiza backups periódicos
        )
    except Exception as e:
        logger.error(f"Erro na execução principal: {e}")
        # Tentar reconectar em caso de erro
        await asyncio.sleep(5)
        return await main()  # Reiniciar em caso de erro

if __name__ == "__main__":
    asyncio.run(main())