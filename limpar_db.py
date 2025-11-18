import os
import psycopg2
from urllib.parse import urlparse

# Pegar a URL do banco do arquivo .env ou usar a do Heroku se configurado localmente
# Se não tiver o .env carregado, você pode colar a URL direto aqui temporariamente no lugar de os.environ...
DB_URL = "postgres://u144tvjabmmpk1:p78e2a6298a5f419ed171947fdbdb70e5c10bd29f6d15767bf91ff5856546632d@c6sfjnr30ch74e.cluster-czrs8kj4isg7.us-east-1.rds.amazonaws.com:5432/d7ge590arsdh5t"

if not DB_URL:
    print("ERRO: DATABASE_URL não encontrada. Certifique-se de rodar com as variáveis de ambiente carregadas.")
    exit(1)

def limpar():
    url = urlparse(DB_URL)
    conn = psycopg2.connect(
        dbname=url.path[1:],
        user=url.username,
        password=url.password,
        host=url.hostname,
        port=url.port or 5432,
        sslmode='require'
    )
    cursor = conn.cursor()
    
    print("1. Apagando tabela antiga 'scheduled_messages'...")
    try:
        cursor.execute("DROP TABLE IF EXISTS scheduled_messages;")
        print("   -> Tabela apagada com sucesso.")
    except Exception as e:
        print(f"   -> Erro ao apagar tabela: {e}")

    print("2. Removendo sessão inválida do número 5538991297071...")
    try:
        cursor.execute("DELETE FROM telethon_sessions WHERE phone_number = '5538991297071';")
        print("   -> Sessão removida com sucesso.")
    except Exception as e:
        print(f"   -> Erro ao remover sessão: {e}")

    conn.commit()
    conn.close()
    print("Concluído! Agora você pode rodar o bot para recriar tudo limpo.")

if __name__ == "__main__":
    limpar()