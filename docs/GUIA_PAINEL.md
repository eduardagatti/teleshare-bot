# Guia do painel

## Colocar no ar (Heroku)

1. Em **Settings > Config Vars**, crie `PAINEL_SENHA` com uma senha forte (mínimo de 10 caracteres).
2. Envie esta versão para o Heroku.
3. Em **Resources**, deixe `web` **ligado** e `worker` **desligado**. Nunca ligue os dois: seriam dois bots na mesma conta, e o Telegram derruba a sessão.
4. Use o plano **Basic** ou superior. No **Eco**, o processo `web` dorme depois de 30 minutos sem visita e as publicações param.
5. Abra `abrir_painel.bat` no Bloco de Notas, troque o endereço pelo do seu app (`https://SEU-APP.herokuapp.com`) e salve. Dois cliques abrem o painel como programa.

## Rodar no seu PC

Copie `.env.example` para `.env`, preencha, rode `pip install -r requirements.txt` e `python main.py`. Depois abra `abrir_painel.bat`. O bot só publica com o PC ligado. Não rode no PC e no Heroku ao mesmo tempo.

## Primeira configuração

Abra o painel: a tela **Início** mostra o passo a passo, com um botão para cada etapa.

1. **Conectar o Telegram**: número, código e, se tiver, a senha de duas etapas.
2. **Copys**: cole todas, com uma linha `---` entre uma e outra. O link entra sozinho no final. Para escolher o lugar, escreva `{link}`.
3. **Mídias**: escolha ou arraste quantas fotos e vídeos quiser. Cada arquivo vira uma mídia.
4. **Clickli**: em **Mais > Ajustes**, cole a chave da API (veja `API_CLICKLI.md`).
5. **Links**: crie o link dos posts e coloque os reservas.
6. **Canais > Montar fila**: escolha os canais, o horário e confira.

## Filas

Com início às 08:00 e 5 minutos entre canais, o primeiro posta às 08:00, o segundo às 08:05, o terceiro às 08:10. Em **Repetir no mesmo dia** você escolhe de hora em hora, a cada 2 horas etc. A fila inteira precisa caber antes de repetir; se não couber, o painel sugere os minutos. Use **Editar** para mudar tudo depois. Toque em um canal para ligar, desligar ou postar na hora.

O que se usa pouco fica em **Mais** e em **Mais opções**: dias da semana, assunto, link por canal, histórico, repasses e agendamentos antigos.

## Como o sorteio funciona

- A copy não repete no mesmo canal. Em **Mais > Ajustes** dá para exigir que não repita em nenhum canal.
- Quando acabam, o canal para e você recebe um aviso. Em **Mais > Ajustes** dá para recomeçar.
- Na mesma rodada da fila, cada canal recebe uma mídia diferente. Na rodada seguinte, elas trocam de canal, e cada canal só repete uma mídia depois de receber todas as outras. Tenha pelo menos uma mídia por canal. Se faltar, o canal não publica e você recebe um aviso. As duas regras mudam em **Mais > Ajustes**.
- Copys diferentes no mesmo horário, enquanto houver quantidade suficiente.
- Se o bot ficar mais de 30 minutos fora do ar, o horário perdido não é publicado depois.
- Não apague das Mensagens Salvas as mídias marcadas com "TeleShare".

## Testes

`DATABASE_URL` precisa apontar para um banco vazio com "teste" no nome. Os testes apagam dados dele.

    DB_SSLMODE=disable python -m pytest tests
