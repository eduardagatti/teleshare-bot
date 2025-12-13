# TeleShare 📱🚀

**TeleShare** – O sistema definitivo de repasse automático e agendamento de mensagens para Telegram (Userbot + Bot Híbrido).

> **Atualização (13/12/2025):** Nova função de **Edição de Repasses** e correções de mídia!

---

### 🔥 Destaques da Nova Versão

1.  **Edição de Repasses (Novo!):**
    * Agora você pode usar `/redirection edit` para alterar os canais de origem e destino de um sistema já existente.
    * **Vantagem:** Adicione ou remova grupos do fluxo sem perder as configurações de filtros, whitelists ou agendamentos vinculados.

2.  **Agendamento "Cloud Native" à Prova de Falhas:**
    * Ao agendar uma mídia (vídeo, foto, documento), o bot salva-a automaticamente nas "Mensagens Salvas" do Userbot.
    * Salva a referência do arquivo (ID + Hash) no banco de dados.
    * **Resultado:** Você pode reiniciar o servidor (Heroku restart) quantas vezes quiser que a mídia **nunca** se perde.

3.  **Formatação 100% Preservada:**
    * Links do menu do Telegram, Markdown (`**negrito**`, `__itálico__`, `[link](url)`), Spoilers e `Código`.
    * **Emojis Premium (CustomEmoji)** mantidos perfeitamente.
    * Botões de URL transparentes (formato `[[Texto do Botão|url]]`).

4.  **Fuso Horário Preciso:**
    * Lógica interna blindada para fusos horários (padrão UTC-4 / Rondônia), garantindo que "Diariamente às 09:00" seja *exatamente* às 09:00, independente da hora do servidor.

---

### 📋 Recursos Principais

#### 🔄 Repasse Automático (Redirecionamento)
* **Multi-origem para Multi-destino:** Um canal pode alimentar vários grupos/canais.
* **Edição Flexível:** Altere as fontes e destinos a qualquer momento sem quebrar a configuração.
* **Álbuns Suportados:** Mídias agrupadas são repassadas juntas.
* **Filtros Inteligentes:** Bloqueie ou permita tipos específicos (texto, foto, vídeo, sticker, áudio, etc.).
* **Whitelist / Blacklist:** Filtre mensagens por palavras-chave.
* **Transformações de Texto:**
    * Substituição (`"velho" → "novo"`).
    * Cabeçalho e Rodapé com suporte a placeholders (`[[Message.Text]]`).
* **Marca D'água (Watermark):** Adicione texto automático em imagens.

#### 📅 Agendamento Profissional
* **Tipos:** Envio Único (`once`) ou Recorrente Diário (`daily`).
* **Mídia Persistente:** Suporte total a fotos, vídeos e documentos sem depender de disco local.
* **Flexibilidade:** Agende para múltiplos sistemas de redirecionamento simultaneamente.

#### 🛠️ Infraestrutura
* **Database:** Suporte nativo a **PostgreSQL** (obrigatório para agendamentos e sessões) + JSON (para configurações locais).
* **Sync:** Edição e deleção de mensagens na origem são refletidas no destino.

---

### 🤖 Lista de Comandos (Admin)

Envie estes comandos no privado para o seu Bot:

| Comando | Descrição |
| :--- | :--- |
| `/start` | Inicia o bot e mostra mensagem de boas-vindas. |
| `/connect` | Inicia o processo de login do Userbot (envia código para o Telegram). |
| `/redirection` | Gerencia os redirecionamentos (add, **edit**, list, remove, status). |
| `/filters` | Configura o que deve ser repassado ou ignorado. |
| `/transform` | Configura substituições de texto e formatação. |
| `/watermark` | Configura marca d'água em imagens. |
| `/schedule` | Inicia o wizard para agendar uma nova mensagem. |
| `/schedule_list` | Lista todas as mensagens agendadas ativas. |
| `/schedule_edit ID` | Edita o conteúdo (texto/mídia) de um agendamento existente. |
| `/schedule_remove ID` | Remove um agendamento específico pelo ID. |
| `/backup` | Força um backup imediato das sessões e configurações para o Banco de Dados. |
| `/config` | Exibe um resumo de todas as configurações atuais. |

---

### 🚀 Instalação e Deploy (Heroku)

Este bot foi otimizado para rodar no Heroku com Add-on de Postgres.

#### Pré-requisitos
* Conta no Heroku.
* API ID e API Hash (obtenha em [my.telegram.org](https://my.telegram.org)).
* Token do Bot (via @BotFather).

#### Configuração de Variáveis (Environment Variables)

Configure as seguintes variáveis no seu painel do Heroku (`Settings` -> `Config Vars`):

* `API_ID`: Seu ID numérico do Telegram.
* `API_HASH`: Seu Hash alfanumérico.
* `BOT_TOKEN`: O token do bot que gerencia os comandos.
* `DATABASE_URL`: (Automático ao adicionar o Heroku Postgres).

#### Instalação Local (Desenvolvimento)

1.  **Clone o repositório:**
    ```bash
    git clone [https://github.com/seu-usuario/TeleShare.git](https://github.com/seu-usuario/TeleShare.git)
    cd TeleShare
    ```

2.  **Instale as dependências:**
    ```bash
    pip install -r requirements.txt
    ```

3.  **Configure o `.env`:**
    Crie um arquivo `.env` na raiz com as variáveis citadas acima.

4.  **Execute:**
    ```bash
    python main.py
    ```

---

### 📦 Estrutura do Projeto

* `main.py`: Ponto de entrada. Gerencia a conexão com o banco e inicia o TeleShare.
* `teleshare.py`: Núcleo do sistema. Gerencia os clientes (Userbots), loop de agendamento e lógica de repasse.
* `session_storage.py`: Gerenciador de conexão com PostgreSQL (Salva sessões e agendamentos).
* `handlers/`:
    * `commands.py`: Lógica de todos os comandos (`/schedule`, `/connect`, `/redirection`, etc.).
    * `messages.py`: Lógica de escuta de novos eventos (mensagens chegando nos canais de origem).
* `utils/`: Utilitários de armazenamento local (JSON) e filtros.

---

### 📝 Licença

Desenvolvido para uso privado e gerenciamento de comunidades.