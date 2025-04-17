import os
from dotenv import load_dotenv

# Carregar variáveis de ambiente do arquivo .env
load_dotenv()

# Configurações do Telegram
API_ID = os.getenv("API_ID")
API_HASH = os.getenv("API_HASH")
BOT_TOKEN = os.getenv("BOT_TOKEN")  

# Configurações do sistema
DATA_DIR = "data"
SESSIONS_DIR = "sessions"

# Garantir que diretórios necessários existam
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(SESSIONS_DIR, exist_ok=True)

# Caminhos para arquivos de dados
REDIRECTIONS_FILE = os.path.join(DATA_DIR, "redirections.json")
USERS_FILE = os.path.join(DATA_DIR, "users.json")
DATABASE_URL = os.environ.get("DATABASE_URL")