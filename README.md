# TeleShare 📱🚀

**TeleShare** – O sistema definitivo de repasse automático e agendamento de mensagens para Telegram (Userbot + Bot Híbrido).

> **Atualização (Dezembro/2025):** Implementação do Sistema "Bala na Agulha" (Link Backup), Assistente de Importação Inteligente e Gerenciamento de Mídia em Nuvem.

---

### 🖥️ Painel

Canais, horários, copys, publicações e links em uma tela só. Veja [docs/GUIA_PAINEL.md](docs/GUIA_PAINEL.md) e [docs/API_CLICKLI.md](docs/API_CLICKLI.md).

---

### 🔥 Destaques da Nova Versão

1.  🛡️ **Sistema "Bala na Agulha" (Link Backup):**
    * **Verificação em Tempo Real:** O bot utiliza `ResolveUsernameRequest` e `CheckChatInviteRequest` para verificar se links ou @mentions nas mensagens agendadas ainda estão ativos antes do envio.
    * **Substituição Automática:** Se um link cair, ele é trocado instantaneamente por um link reserva configurado.
    * **Atualização em Lote (Batch Update):** Ao detectar um link expirado, o sistema varre todos os outros agendamentos e atualiza o link permanentemente em toda a base de dados.
    * **Notificação Inteligente:** O usuário recebe um alerta via bot com botões interativos para cadastrar novos reservas assim que um backup é utilizado.

2.  📥 **Wizard de Importação Inteligente:**
    * Permite copiar todas as mensagens de um sistema de redirecionamento para outro de forma instantânea.
    * **Análise de Links em Massa:** O assistente identifica todos os links contidos nas mensagens e permite que você os substitua globalmente durante a cópia.
    * **Status de Importação:** Escolha se as mensagens importadas devem iniciar como "Ativas" ou "Pausadas".

3.  📋 **Resgate de Mensagem Original:**
    * Função para receber em suas "Mensagens Salvas" a versão exata do agendamento (com formatação, botões e emojis premium) para conferência ou edição manual via comando `preview_sched`.

4.  📊 **Ordenação e Visualização Customizável:**
    * Menu `/config` para definir como as listas de agendamentos e repasses são exibidas (por Horário, ID, Mais Recentes ou Ordem Alfabética).

---

### 📋 Recursos Principais

#### 🔄 Repasse Automático (Redirecionamento)
* **Multi-origem para Multi-destino:** Um canal pode alimentar vários grupos/canais simultaneamente.
* **Edição de Fluxos:** Altere fontes e destinos sem perder filtros ou configurações pré-existentes.
* **Álbuns e Formatação:** Suporte total a mídias agrupadas e preservação de entidades Premium (Emojis Customizados, Spoilers, etc.).
* **Transformações Dinâmicas:** Substituição de texto via Regex, adição de cabeçalhos/rodapés e Marca D'água automática em imagens.

#### 📅 Agendamento Profissional
* **Mídia Cloud Persistent:** Fotos e vídeos são salvos nas "Mensagens Salvas" do Userbot, garantindo que o envio nunca falhe por perda de arquivos locais.
* **Tipos de Envio:** Único (`once`) ou Recorrente Diário (`daily`) com lógica blindada para o fuso horário de São Mateus do Sul (UTC-3).
* **Ações em Massa:** Ative, pause ou exclua agendamentos em lote por sistema ou por status.

---

### 🤖 Lista de Comandos (Admin)

| Comando | Descrição |
| :--- | :--- |
| `/start` | Inicia o bot e exibe o menu principal interativo. |
| `/connect` | Inicia o login do Userbot (suporta 2FA com prefixo 'aa'). |
| `/chats` | **(Novo)** Lista todos os IDs e nomes de chats onde sua conta está presente. |
| `/redirection` | Gerencia os fluxos de repasse automático. |
| `/schedule` | Inicia o wizard para criar novas mensagens agendadas. |
| `/schedule_list` | Lista agendamentos com suporte a filtros e ordenação. |
| `/config` | Personaliza as preferências de visualização e ordenação do sistema. |
| `/backup` | Força o backup manual de todas as sessões e dados para o PostgreSQL. |

---

### 🚀 Instalação e Deploy (Heroku)

Este bot foi otimizado para rodar no Heroku com o Add-on **Heroku Postgres**.

#### Configuração de Variáveis (Config Vars)
* `API_ID`: Seu ID numérico do Telegram.
* `API_HASH`: Seu Hash alfanumérico.
* `BOT_TOKEN`: Token gerado pelo @BotFather.
* `DATABASE_URL`: URL de conexão do PostgreSQL.
* `PAINEL_SENHA`: Senha do painel (mínimo de 10 caracteres).

#### Instalação Local
1.  Instale as dependências: `pip install -r requirements.txt`.
2.  Configure o arquivo `.env` na raiz do projeto.
3.  Execute: `python main.py`.

---

### 📦 Estrutura do Projeto
* `main.py`: Ponto de entrada, gerenciamento de conexão e monitoramento de recursos.
* `teleshare.py`: Núcleo do sistema, lógica de Link Backup e loop de agendamentos.
* `handlers/commands.py`: Gerenciamento de menus, Wizards de importação e comandos administrativos.
* `handlers/messages.py`: Lógica de repasse, processamento de álbuns e transformações de texto.
* `utils/storage.py`: Persistência de dados local (JSON) e integração com backup em DB.

---
**Desenvolvido para uso profissional e gerenciamento de comunidades.**