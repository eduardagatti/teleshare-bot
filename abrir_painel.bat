@echo off
rem Abre o painel em uma janela propria, sem barra de navegador.
rem Se o bot roda no Heroku, troque o endereco abaixo pelo do seu app.
set PAINEL=http://127.0.0.1:8080
start "" msedge --app=%PAINEL%
