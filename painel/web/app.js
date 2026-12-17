'use strict';
const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
const e = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ler = k => { try { return localStorage.getItem(k) } catch { return null } };
const guardar = (k, v) => { try { localStorage.setItem(k, v) } catch {} };
const TELAS = {inicio:'Início', canais:'Canais', midias:'Mídias', copys:'Copys', links:'Links', mais:'Mais', historico:'Histórico', contas:'Contas', ajustes:'Ajustes', repasses:'Repasses', agendamentos:'Agendamentos antigos'};
const MENU = {inicio:'M4 11 12 4l8 7v9h-5v-6H9v6H4z', canais:'M4 6h16M4 12h16M4 18h10', midias:'M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4', copys:'M5 4h14v16H5zM8 9h8M8 13h8M8 17h4', links:'M10 14a4 4 0 0 0 6 0l3-3a4 4 0 0 0-6-6l-1 1M14 10a4 4 0 0 0-6 0l-3 3a4 4 0 0 0 6 6l1-1', mais:'M5 12h.01M12 12h.01M19 12h.01'};
const DIAS = ['Seg','Ter','Qua','Qui','Sex','Sáb','Dom'];
const ST = {enviado:['Enviado','bom'], enviando:['Enviando','meio'], falhou:['Falhou','ruim'], sem_copy:['Sem copy','ruim'], sem_midia:['Sem mídia','ruim'], incerto:['Incerto','meio'], ok:['Funcionando','bom'], novo:['Verificando','meio'], instavel:['Pode ter caído','meio'], caiu:['Caiu','ruim']};
const FUSO = 'America/Sao_Paulo';
const quando = d => d ? new Date(d).toLocaleString('pt-BR', {day:'2-digit', month:'2-digit', hour:'2-digit', minute:'2-digit', timeZone:FUSO}) : '';
const hora = d => new Date(d).toLocaleTimeString('pt-BR', {hour:'2-digit', minute:'2-digit', timeZone:FUSO});
const hm = m => `${String(m / 60 | 0).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;
const minutos = d => { const [h, m] = hora(d).split(':'); return h * 60 + +m };
const st = s => { const [t, c] = ST[s] || [s, 'meio']; return `<span class="st ${c}">${e(t)}</span>` };
const plural = (n, um, varios) => `${n} ${n === 1 ? um : varios}`;
let tela = 'inicio', conta = ler('conta'), contas = [], dados = {}, sel = new Set(), busca = '', acoes = {}, geracao = 0;

function recado(t, ruim) { const d = document.createElement('div'); d.textContent = t; if (ruim) d.className = 'ruim'; $('#recados').append(d); setTimeout(() => d.remove(), ruim ? 8000 : 3500) }
// Com uma janela aberta, o erro aparece dentro dela (fora, ficaria escondido atrás).
function aviso(t) {
  const f = $('#janela[open] form'); if (!f) return recado(t, true);
  let p = $('.erro', f); if (!p) { p = document.createElement('p'); p.className = 'erro'; p.setAttribute('role', 'alert'); f.insertBefore(p, $('.pe', f)) }
  p.textContent = t;
}
async function api(caminho, corpo) {
  const op = {headers:{'X-Painel':'1'}};
  if (corpo instanceof FormData) { op.method = 'POST'; corpo.append('conta', conta); op.body = corpo }
  else if (corpo) { op.method = 'POST'; op.headers['Content-Type'] = 'application/json'; op.body = JSON.stringify({conta, ...corpo}) }
  else if (conta) caminho += (caminho.includes('?') ? '&' : '?') + 'conta=' + encodeURIComponent(conta);
  let r; try { r = await fetch('/api/' + caminho, op) } catch { throw Error('Sem conexão com o bot. Ele está ligado?') }
  const d = await r.json().catch(() => ({erro:`Resposta inesperada (${r.status})`}));
  if (r.status === 401 && caminho !== 'entrar') { login(); throw Error('Entre de novo') }
  if (!r.ok) throw Error(d.erro || 'Algo deu errado');
  return d;
}
async function fazer(bt, f, msg) {
  if (bt) bt.disabled = true;
  try { await f(); if (msg) recado(msg); return true } catch (x) { aviso(x.message); return false } finally { if (bt) bt.disabled = false }
}
function janela(html, salvar) {
  const j = $('#janela'); j.innerHTML = `<form method="dialog">${html}</form>`;
  const f = $('form', j);
  f.onsubmit = async ev => { ev.preventDefault(); $('.erro', f)?.remove(); let fica = false; if (salvar && await fazer(ev.submitter, async () => { fica = await salvar(f) === false }) && !fica) { j.close(); pintar() } };
  f.addEventListener('invalid', ev => ev.target.closest('details')?.setAttribute('open', ''), true);
  $$('[data-fechar]', j).forEach(b => b.onclick = () => j.close());
  if (!j.open) j.showModal(); return f;
}
const pe = (t, c = 'forte') => `<div class="pe"><button type="button" data-fechar>Cancelar</button><button class="${c}">${t}</button></div>`;
const confirmar = (titulo, texto, botao, f, c = 'perigo') => janela(`<h2>${e(titulo)}</h2><p>${e(texto)}</p>${pe(botao, c)}`, f);
const campo = (nome, rot, v = '', dica = '', extra = '') => `<label class="campo"><span>${rot}</span><input name="${nome}" value="${e(v)}" ${extra}>${dica ? `<small>${dica}</small>` : ''}</label>`;
const campoLink = v => `<label class="campo"><span>Link</span><select name="link_id"><option value="">O link principal</option>${(dados.links || []).map(l => `<option value="${l.id}" ${l.id === v ? 'selected' : ''}>${e(l.nome)}</option>`).join('')}</select></label>`;
const campoCat = v => campo('categoria', 'Assunto', v, 'Um canal com assunto só usa mídias e copys do mesmo assunto.', 'maxlength="40" placeholder="Qualquer um"');
const campoDias = dias => `<fieldset class="campo"><legend>Dias</legend><div class="dias">${DIAS.map((d, i) => `<label><input type="checkbox" name="dia" value="${i}" ${dias.includes(i) ? 'checked' : ''}><span>${d}</span></label>`).join('')}</div></fieldset>`;
const lerDias = f => $$('[name=dia]:checked', f).map(x => +x.value);
const opcoes = (html, t = 'Mais opções') => `<details><summary>${t}</summary>${html}</details>`;
const num = v => v ? +v : null;
const mm = v => v.split(':').reduce((h, m) => h * 60 + +m, 0);
const vazio = (t, p, bt = '') => `<div class="vazio"><h2>${t}</h2><p>${p}</p>${bt}</div>`;
const topo = (bts = '') => `<div class="topo">${MENU[tela] ? '' : '<button class="voltar" data-ir="mais">Voltar</button>'}<h1>${TELAS[tela]}</h1>${bts}</div>`;
const icone = d => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`;
const cada = m => m % 60 ? `a cada ${m} minutos` : m === 60 ? 'de hora em hora' : `a cada ${m / 60} horas`;

function login() {
  $('#app').innerHTML = `<div class="entrar"><form><img src="/icone.svg" alt=""><h1>TeleShare</h1><label class="campo"><span>Senha do painel</span><input type="password" name="senha" autocomplete="current-password" required autofocus></label><button class="forte">Entrar</button></form></div>`;
  $('form').onsubmit = ev => { ev.preventDefault(); fazer(ev.submitter, async () => { await api('entrar', {senha: ev.target.senha.value}); await iniciar() }) };
}
async function iniciar() {
  contas = await api('contas');
  if (!contas.some(c => c.conta === conta)) conta = contas[0]?.conta || null;
  if (!conta) tela = 'contas';
  moldura(); pintar();
}
function moldura() {
  $('#app').innerHTML = `<div class="quadro"><nav aria-label="Menu"><div class="nome"><img src="/icone.svg" alt="">TeleShare</div>${Object.entries(MENU).map(([k, d]) => `<button data-tela="${k}" data-ir="${k}">${icone(d)}<span>${TELAS[k]}</span></button>`).join('')}
  ${contas.length > 1 ? `<label class="fim">Conta<select id="conta">${contas.map(c => `<option value="${e(c.conta)}" ${c.conta === conta ? 'selected' : ''}>+${e(c.conta.replace('+', ''))}</option>`).join('')}</select></label>` : ''}</nav><main></main></div>`;
  if ($('#conta')) $('#conta').onchange = ev => { conta = ev.target.value; guardar('conta', conta); dados = {}; sel.clear(); pintar() };
  marcarMenu();
}
const marcarMenu = () => $$('[data-tela]').forEach(b => b.dataset.tela === (MENU[tela] ? tela : 'mais') ? b.setAttribute('aria-current', 'page') : b.removeAttribute('aria-current'));
function ir(t) { tela = t; sel.clear(); busca = ''; dados.escolher = false; marcarMenu(); $('main').innerHTML = topo() + '<p class="dica">Carregando…</p>'; scrollTo(0, 0); pintar() }
async function pintar() {
  const g = ++geracao, t = tela;
  if (!conta && !['contas', 'ajustes', 'mais'].includes(t)) { $('main').innerHTML = topo() + vazio('Conecte seu Telegram', 'Use a conta que administra os seus canais.', '<button class="forte grande" data-ir="contas">Conectar</button>'); return }
  try { acoes = {}; barraHtml = () => ''; const html = await PAGINAS[t](); if (g !== geracao || !$('main')) return; $('main').innerHTML = html; depois[t]?.() }
  catch (x) { if (g === geracao && $('main')) $('main').innerHTML = topo() + `<div class="alerta"><p>${e(x.message)}</p></div>` }
}
document.addEventListener('click', ev => {
  const i = ev.target.closest('[data-ir]'); if (i) return ir(i.dataset.ir);
  const b = ev.target.closest('[data-a]'); if (b && acoes[b.dataset.a]) acoes[b.dataset.a](b, b.dataset.id);
});
document.addEventListener('change', ev => {
  const c = ev.target.closest('[data-sel]'); if (!c) return;
  if (c.dataset.sel === '*') $$('[data-sel]').forEach(x => { if (x.dataset.sel !== '*' && !x.closest('[hidden]')) { x.checked = c.checked; marcar(x) } }); else marcar(c);
  barra();
});
const marcar = x => { if (x.dataset.sel !== '*') { sel[x.checked ? 'add' : 'delete'](x.dataset.sel); x.closest('.item, tr')?.classList.toggle('sel', x.checked) } };
let barraHtml = () => '';
function barra() { let b = $('.barra'); if (!sel.size) return b?.remove(); if (!b) { b = document.createElement('div'); b.className = 'barra'; $('main').append(b) } b.innerHTML = `<b>${plural(sel.size, 'marcado', 'marcados')}</b>${barraHtml()}` }
const caixa = id => `<input type="checkbox" data-sel="${e(id)}" aria-label="Marcar" ${sel.has(String(id)) ? 'checked' : ''}>`;
const campoBusca = p => `<input id="busca" type="search" placeholder="${p}" aria-label="${p}" value="${e(busca)}">`;
function ligarBusca() { const f = () => $$('main [data-t]').forEach(x => x.hidden = !x.dataset.t.includes(busca.toLowerCase())); const b = $('#busca'); if (b) { b.oninput = () => { busca = b.value; f() }; f() } barra() }

function lerHoras(t) {
  const r = new Set();
  for (const p of t.split(/[\s,;]+/).filter(Boolean)) { const m = /^(\d{1,2})(?:[:hH](\d{2})?)?$/.exec(p); if (!m || m[1] > 23 || (m[2] || 0) > 59) throw Error(`Não entendi o horário "${p}". Use 09:00, 14:30, 20:15`); r.add(m[1] * 60 + +(m[2] || 0)) }
  return [...r].sort((a, b) => a - b);
}
const simples = c => ({chat_id: c.chat_id, titulo: c.titulo});
// Fila em 3 passos: canais, horário, conferir.
function montarFila(q) {
  const todos = dados.canais.filter(c => c.pode);
  let ordem = q ? q.canais.map(id => dados.canais.find(c => c.chat_id === id)).filter(Boolean).map(simples) : [], passo = q ? 2 : 1;
  const v = {nome: q?.nome || 'Fila ' + (dados.filas.length + 1), inicio: q?.inicio ?? 480, intervalo: q?.intervalo ?? 5, repetir: q?.repetir ?? 0, ate: q?.repetir ? q.ate : 1200, dias: q?.dias || [0,1,2,3,4,5,6]};
  const prontas = [0, 60, 120, 180, 240, 360]; let outro = !prontas.includes(v.repetir);
  const rodadas = () => { const r = [v.inicio]; if (v.repetir > 0) for (let t = v.inicio + v.repetir; t <= v.ate; t += v.repetir) r.push(t); return r };
  const problema = () => { const n = ordem.length;
    if (!(v.intervalo >= 1)) return ['Escolha quantos minutos entre um canal e outro.'];
    if (v.repetir && n * v.intervalo > v.repetir) { const c = Math.floor(v.repetir / n); return [`São ${n} canais de ${v.intervalo} em ${v.intervalo} minutos: a volta leva ${n * v.intervalo} minutos e não cabe antes de repetir.`, c] }
    if (rodadas().at(-1) + (n - 1) * v.intervalo > 1439) return ['Os últimos canais passariam da meia-noite. Comece mais cedo ou diminua os minutos.'];
    if (!v.dias.length) return ['Escolha pelo menos um dia.']; return null };
  const passos = `<ol class="passos">${['Canais', 'Horário', 'Conferir'].map((t, i) => `<li><button type="button" data-passo="${i + 1}">${i + 1}. ${t}</button></li>`).join('')}</ol>`;
  const f = janela(`<h2>${q ? 'Editar fila' : 'Montar fila'}</h2>${passos}<div id="passo"></div><div class="pe"><button type="button" data-fechar>Cancelar</button><button class="forte" id="seguir"></button></div>`, async () => {
    if (passo === 1 && !ordem.length) throw Error('Marque pelo menos um canal');
    if (passo === 2 && problema()) throw Error(problema()[0]);
    if (passo < 3) { passo++; desenhar(); return false }
    await api('filas', {...v, ate: v.repetir ? v.ate : 1439, id: q?.id, canais: ordem}); recado('Fila salva') });
  const aviso2 = () => { const p = problema(), a = $('#conta-fila', f); if (!a) return; a.className = p ? 'erro' : 'frase';
    const r = rodadas(); a.innerHTML = p ? `${e(p[0])}${p[1] >= 1 ? ` <button type="button" data-ajuste="${p[1]}">Usar ${plural(p[1], 'minuto', 'minutos')}</button>` : ''}` : `${e(ordem[0].titulo)} às ${hm(r[0])}${ordem[1] ? `, ${e(ordem[1].titulo)} às ${hm(r[0] + v.intervalo)}${ordem[2] ? ' e assim por diante' : ''}` : ''}. ${r.length > 1 ? `São ${r.length} posts por dia em cada canal.` : 'Um post por dia em cada canal.'}` };
  const desenhar = () => {
    $('.erro', f)?.remove(); $$('[data-passo]', f).forEach(b => +b.dataset.passo === passo ? b.setAttribute('aria-current', 'step') : b.removeAttribute('aria-current'));
    $('#seguir', f).textContent = passo < 3 ? 'Continuar' : 'Salvar fila';
    const d = $('#passo', f);
    if (passo === 1) {
      d.innerHTML = `<p>Marque os canais na ordem em que devem postar.</p>${todos.length > 8 ? '<input type="search" id="achar" placeholder="Buscar canal" aria-label="Buscar canal">' : ''}<div class="escolha">${todos.map(c => { const i = ordem.findIndex(o => o.chat_id === c.chat_id); return `<label data-n="${e(c.titulo.toLowerCase())}"><input type="checkbox" value="${e(c.chat_id)}" ${i < 0 ? '' : 'checked'}><span>${e(c.titulo)}${c.fila_id && c.fila_id !== q?.id ? `<small>sai da ${e(dados.filas.find(x => x.id === c.fila_id)?.nome)}</small>` : ''}</span><b>${i < 0 ? '' : i + 1 + 'º'}</b></label>` }).join('') || '<p class="dica">Nenhum canal em que esta conta possa postar.</p>'}</div>`;
      if ($('#achar', d)) $('#achar', d).oninput = ev => $$('[data-n]', d).forEach(x => x.hidden = !x.dataset.n.includes(ev.target.value.toLowerCase()));
    } else if (passo === 2) {
      d.innerHTML = `<div class="dupla">${campo('inicio', 'Começa às', hm(v.inicio), '', 'type="time" required')}${campo('intervalo', 'Minutos entre canais', v.intervalo, '', 'type="number" min="1" max="720" required')}</div>
      <label class="campo"><span>Repetir no mesmo dia</span><select name="rep">${prontas.map(m => `<option value="${m}" ${!outro && v.repetir === m ? 'selected' : ''}>${m ? cada(m)[0].toUpperCase() + cada(m).slice(1) : 'Não repetir'}</option>`).join('')}<option value="outro" ${outro ? 'selected' : ''}>Outro tempo</option></select></label>
      <div class="dupla" id="rep2">${outro ? campo('repetir', 'Repetir a cada (minutos)', v.repetir, '', 'type="number" min="1" max="1439"') : ''}${v.repetir || outro ? campo('ate', 'Última volta começa até', hm(v.ate), '', 'type="time"') : ''}</div><p id="conta-fila"></p>
      ${opcoes(campoDias(v.dias) + campo('nome', 'Nome da fila', v.nome, '', 'required maxlength="60"'))}`; aviso2();
    } else {
      const r = rodadas();
      d.innerHTML = `<p>${r.length > 1 ? `Primeira volta do dia. Depois repete ${cada(v.repetir)}, até ${hm(r.at(-1))}.` : 'Confira a ordem e os horários.'}</p><div class="escolha ordem">${ordem.map((c, i) => `<div><span class="hora">${hm(v.inicio + i * v.intervalo)}</span><span>${e(c.titulo)}</span><button type="button" data-m="-1" data-i="${i}" aria-label="Subir ${e(c.titulo)}" ${i ? '' : 'disabled'}>↑</button><button type="button" data-m="1" data-i="${i}" aria-label="Descer ${e(c.titulo)}" ${i < ordem.length - 1 ? '' : 'disabled'}>↓</button></div>`).join('')}</div>`;
    }
  };
  f.addEventListener('click', ev => {
    const p = ev.target.closest('[data-passo]'), m = ev.target.closest('[data-m]'), a = ev.target.closest('[data-ajuste]');
    if (p && ordem.length && (+p.dataset.passo < 3 || !problema())) { passo = +p.dataset.passo; desenhar() }
    if (m) { const i = +m.dataset.i, [x] = ordem.splice(i, 1); ordem.splice(i + +m.dataset.m, 0, x); desenhar() }
    if (a) { v.intervalo = +a.dataset.ajuste; desenhar() }
  });
  f.addEventListener('input', ev => { const t = ev.target; $('p.erro[role=alert]', f)?.remove();
    if (passo === 1 && t.type === 'checkbox') { if (t.checked) ordem.push(simples(todos.find(c => c.chat_id === t.value))); else ordem = ordem.filter(o => o.chat_id !== t.value); $$('.escolha label', f).forEach(l => { const i = ordem.findIndex(o => o.chat_id === $('input', l).value); $('b', l).textContent = i < 0 ? '' : i + 1 + 'º' }); return }
    if (t.name === 'inicio' || t.name === 'ate') { if (t.value) v[t.name] = mm(t.value) } else if (t.name === 'intervalo' || t.name === 'repetir') v[t.name] = Math.round(+t.value) || 0; else if (t.name === 'nome') v.nome = t.value; else if (t.name === 'dia') v.dias = lerDias(f);
    else if (t.name === 'rep') { outro = t.value === 'outro'; v.repetir = outro ? (v.repetir || 90) : +t.value; return desenhar() }
    aviso2() });
  desenhar();
}
function abrirCanal(c) {
  const q = dados.filas.find(q => q.id === c.fila_id), usado = c.resta != null;
  const f = janela(`<h2>${e(c.titulo)}</h2>${c.erro ? `<p class="erro">${e(c.erro)}</p>` : ''}
  <label class="chave"><input type="checkbox" name="ativo" ${c.ativo ? 'checked' : ''}><span>Postar automaticamente neste canal</span></label>
  ${q ? `<p>Está na <b>${e(q.nome)}</b>, ${q.canais.indexOf(c.chat_id) + 1}º da ordem. Posta às ${c.horarios.slice(0, 4).map(hm).join(', ')}${c.horarios.length > 4 ? ' e mais ' + (c.horarios.length - 4) : ''}.</p>` : ''}
  ${usado ? '<button type="button" id="ja">Postar agora</button>' : ''}
  ${(h => q ? opcoes(h) : h)(`${campo('horarios', 'Horários só deste canal', c.horarios.map(hm).join(', '), q ? 'Se mudar, o canal sai da fila.' : 'Separe com vírgula: 09:00, 14:30', 'placeholder="09:00, 14:30"')}${q ? campoDias(c.dias) + campoCat(c.categoria) + campoLink(c.link_id) : opcoes(campoDias(c.dias) + campoCat(c.categoria) + campoLink(c.link_id))}`)}${pe('Salvar')}`,
  async f => { const horarios = lerHoras(f.horarios.value), dias = lerDias(f); if (f.ativo.checked && !horarios.length) throw Error('Coloque pelo menos um horário'); if (!dias.length) throw Error('Escolha pelo menos um dia');
    await api('canais', {canais: [simples(c)], mudar: {horarios, dias, categoria: f.categoria.value, link_id: num(f.link_id.value), ativo: f.ativo.checked}}); recado('Canal salvo') });
  if ($('#ja', f)) $('#ja', f).onclick = () => confirmar('Postar agora?', `Vai sair um post de verdade em ${c.titulo}.`, 'Postar agora', async () => { await api('publicar-agora', {chat_id: c.chat_id}); recado('Postado') }, 'forte');
}
async function medir(arq) {  // medidas e miniatura saem do próprio navegador
  const url = URL.createObjectURL(arq), video = arq.type.startsWith('video/');
  try {
    const el = await new Promise((ok, ruim) => { const x = document.createElement(video ? 'video' : 'img'); x.muted = true; x.onerror = ruim; x[video ? 'onloadeddata' : 'onload'] = () => ok(x); x.src = url; setTimeout(ruim, 8000) });
    const w = el.videoWidth || el.naturalWidth, h = el.videoHeight || el.naturalHeight, k = Math.min(1, 320 / Math.max(w, h)), c = document.createElement('canvas');
    c.width = w * k; c.height = h * k; c.getContext('2d').drawImage(el, 0, 0, c.width, c.height);
    return {mini: await new Promise(r => c.toBlob(r, 'image/jpeg', .8)), med: video ? {w, h, s: Math.round(el.duration) || 0} : {}};
  } catch { return {med: {}} } finally { URL.revokeObjectURL(url) }
}

async function subirMidias(arqs, album) {
  const grupos = album ? [arqs] : arqs.map(a => [a]); let certas = 0; const falhas = [];
  for (const [i, g] of grupos.entries()) {
    const p = $('#subindo'); if (p) { p.hidden = false; p.textContent = `Enviando ${i + 1} de ${grupos.length}…` }
    try { const m = []; for (const a of g) m.push(await medir(a)); const fd = new FormData();
      fd.append('nome', (g[0].name.replace(/\.[^.]+$/, '') || 'Mídia').slice(0, 120)); fd.append('medidas', JSON.stringify(m.map(x => x.med))); if (m[0].mini) fd.append('miniatura', m[0].mini, 'm.jpg'); g.forEach(a => fd.append('arquivo', a, a.name));
      await api('publicacoes', fd); certas++ } catch (x) { falhas.push(`${g[0].name}: ${x.message}`) }
  }
  if (certas) recado(plural(certas, 'mídia recebida', 'mídias recebidas')); falhas.slice(0, 3).forEach(x => recado(x, true)); if (tela === 'midias') pintar();
}

const PAGINAS = {
  async inicio() {
    const r = await api('resumo'), t = r.tem;
    acoes.pausa = b => fazer(b, async () => { await api('ajustes', {pausado: !r.pausado}); pintar() });
    const passos = [['Conectar o Telegram', t.conta, 'contas', 'Conectar'], ['Colocar as copys', t.copys, 'copys', 'Colocar'], ['Colocar fotos e vídeos', t.midias, 'midias', 'Colocar'], ['Ligar o clickli', t.api, 'ajustes', 'Ligar'], ['Criar o link dos posts', t.links, 'links', 'Criar'], ['Montar a fila dos canais', r.canais, 'canais', 'Montar']];
    const falta = passos.findIndex(p => !p[1]), essencial = t.conta && t.copys && r.canais;
    const avisos = [...r.links_ruins.filter(l => l.status === 'caiu').map(l => [`O link ${l.nome} caiu e precisa de um novo.`, 'links', 'Resolver']), ...r.canais_erro.map(c => [`${c.titulo} parou: a conta não consegue postar lá.`, 'canais', 'Ver canal']),
      ...r.faltam_midias.slice(0, 1).map(m => [`Faltam ${plural(m.precisa - m.tem, 'mídia', 'mídias')} para todos os canais postarem.`, 'midias', 'Colocar mídias']), ...(x => x.length && r.copys_acabaram === 'parar' ? [[x.some(c => !c.resta) ? `Acabaram as copys em ${plural(x.filter(c => !c.resta).length, 'canal', 'canais')}.` : `As copys estão acabando em ${plural(x.length, 'canal', 'canais')}.`, 'copys', 'Colocar copys']] : [])(r.estoque.filter(x => x.resta <= r.aviso_estoque)), ...(essencial && !t.conta ? [['O Telegram está desconectado.', 'contas', 'Conectar']] : [])];
    const prox = r.proximas[0];
    return `<section class="estado ${r.pausado ? 'parado' : ''}"><div><h1>${r.pausado ? 'Está tudo pausado' : !essencial ? 'Vamos deixar tudo pronto' : prox ? `Próximo post às ${hora(prox.quando)}` : 'Nenhum post marcado'}</h1><p>${r.pausado ? 'Nada será postado até você ligar de novo.' : !essencial ? 'Siga os passos abaixo, um de cada vez.' : `${prox ? e(prox.titulo) + '. ' : ''}${r.hoje.enviados ? `Hoje já ${r.hoje.enviados === 1 ? 'saiu 1 post' : `saíram ${r.hoje.enviados} posts`}.` : 'Hoje ainda não saiu nenhum post.'}`}</p></div>${essencial || r.pausado ? `<button class="grande" data-a="pausa">${r.pausado ? 'Ligar de novo' : 'Pausar tudo'}</button>` : ''}</section>` +
    (essencial ? avisos.map(([x, ir, b]) => `<div class="alerta"><p>${e(x)}</p><button data-ir="${ir}">${b}</button></div>`).join('') : '') +
    (falta >= 0 ? `<section class="bloco"><h2>${essencial ? 'Falta terminar' : 'Passo a passo'}</h2><ol class="tarefas">${passos.map(([x, feito, ir, b], i) => essencial && feito ? '' : `<li class="${feito ? 'feito' : ''}"><i>${feito ? '✓' : i + 1}</i><span>${x}</span>${feito ? '' : `<button class="${i === falta ? 'forte' : ''}" data-ir="${ir}">${b}</button>`}</li>`).join('')}</ol></section>` : '') +
    (r.proximas.length > 1 ? `<section class="bloco"><h2>Depois</h2><ul class="agenda">${r.proximas.slice(1, 7).map(p => `<li><b>${hora(p.quando)}</b><span>${e(p.titulo)}</span><small>${new Date(p.quando).toLocaleDateString('pt-BR', {timeZone: FUSO}) === new Date(r.agora).toLocaleDateString('pt-BR', {timeZone: FUSO}) ? '' : 'amanhã'}</small></li>`).join('')}</ul></section>` : '');
  },
  async canais() {
    const [cs, l, filas] = await Promise.all([api('canais' + (dados.forcar ? '?atualizar=1' : '')), api('links'), api('filas')]); Object.assign(dados, {forcar: 0, canais: cs, links: l.links, filas});
    const acha = id => cs.find(c => c.chat_id === id);
    acoes.nova = () => montarFila(); acoes.editar = (b, id) => montarFila(filas.find(q => q.id == id)); acoes.canal = (b, id) => abrirCanal(acha(id));
    acoes.atualizar = b => { dados.forcar = 1; b.disabled = true; b.textContent = 'Atualizando…'; pintar() };
    acoes.liga = (b, id) => { const q = filas.find(q => q.id == id); fazer(b, async () => { await api('filas', {id: q.id, ativa: !q.ativa}); pintar() }, q.ativa ? 'Fila pausada' : 'Fila ligada') };
    acoes.apagar = (b, id) => { const q = filas.find(q => q.id == id); confirmar(`Apagar ${q.nome}?`, 'Os canais dela param de postar.', 'Apagar', async () => { await api('filas', {id: +id, ativa: false}); await api('filas', {id: +id, apagar: true}); recado('Fila apagada') }) };
    const resto = cs.filter(c => c.pode && !c.fila_id).sort((a, b) => b.ativo - a.ativo || a.titulo.localeCompare(b.titulo));
    const linha = (c, h) => `<li class="item"><button data-a="canal" data-id="${e(c.chat_id)}">${h ? `<span class="hora">${h}</span>` : ''}<span>${e(c.titulo)}</span><small class="${c.erro ? 'st ruim' : ''}">${c.erro ? 'Parou' : c.ativo ? (h ? '' : c.horarios.map(hm).slice(0, 3).join(', ')) : 'Desligado'}</small></button></li>`;
    return topo(filas.length ? '<button class="forte" data-a="nova">Montar outra fila</button>' : '') +
    (filas.length ? filas.map(q => `<section class="bloco fila ${q.ativa ? '' : 'off'}"><div class="cabeca"><div><h2>${e(q.nome)}${q.ativa ? '' : ' (pausada)'}</h2><p>Começa às ${hm(q.inicio)}, ${q.intervalo} min entre canais${q.repetir ? `, repete ${cada(q.repetir)} até ${hm(q.ate)}` : ''}.</p></div><div class="linha"><button data-a="editar" data-id="${q.id}">Editar</button><button data-a="liga" data-id="${q.id}">${q.ativa ? 'Pausar' : 'Ligar'}</button><button class="texto perigo" data-a="apagar" data-id="${q.id}">Apagar</button></div></div><ul class="itens">${q.canais.map((id, i) => acha(id) && linha(acha(id), hm(q.inicio + i * q.intervalo))).filter(Boolean).join('')}</ul></section>`).join('')
      : vazio('Monte sua primeira fila', 'Escolha os canais e a hora de começar. Eles postam um depois do outro.', '<button class="forte grande" data-a="nova">Montar fila</button>')) +
    (resto.length ? `<section class="bloco"><div class="cabeca"><h2>${filas.length ? 'Fora da fila' : 'Seus canais'}</h2><button class="texto" data-a="atualizar">Atualizar lista</button></div><ul class="itens">${resto.map(c => linha(c)).join('')}</ul></section>` : filas.length ? '' : '<p><button data-a="atualizar">Atualizar lista</button></p>');
  },
  async midias() {
    const [ps, l] = await Promise.all([api('publicacoes'), api('links')]); dados.pubs = ps; dados.links = l.links;
    acoes.importar = b => fazer(b, async () => { const s = await api('salvas');
      janela(`<h2>Pegar do Telegram</h2>${s.length ? `<p>Marque as mídias das suas Mensagens Salvas.</p><div class="galeria mini">${s.map(x => `<label class="foto-op"><input type="checkbox" name="m" value="${x.ids.join()}"><img loading="lazy" alt="${e(x.texto || x.tipo)}" src="/api/salvas/${x.ids[0]}/miniatura?conta=${encodeURIComponent(conta)}"></label>`).join('')}</div>${pe('Usar marcadas')}` : '<p>Não achei fotos nem vídeos nas Mensagens Salvas. Encaminhe para lá pelo Telegram e tente de novo.</p><div class="pe"><button type="button" data-fechar>Fechar</button></div>'}`,
      async f => { const m = $$('[name=m]:checked', f); if (!m.length) throw Error('Marque pelo menos uma'); for (const x of m) { const ids = x.value.split(',').map(Number); await api('salvas/importar', {ids, nome: (s.find(y => y.ids.join() === x.value).texto || 'Mídia ' + ids[0]).slice(0, 120)}) } recado(plural(m.length, 'mídia adicionada', 'mídias adicionadas')) }) });
    acoes.abrir = (b, id) => { const p = ps.find(p => p.id == id); const f = janela(`${p.tem_miniatura ? `<img class="grande-foto" alt="" src="/api/publicacoes/${p.id}/miniatura">` : ''}${p.estado === 'erro' ? `<p class="erro">Não está sendo usada. ${e(p.erro)}</p>` : ''}<label class="chave"><input type="checkbox" name="ativa" ${p.ativa ? 'checked' : ''}><span>Usar nos posts</span></label>${opcoes(campo('nome', 'Nome', p.nome, '', 'required') + campoCat(p.categoria) + campoLink(p.link_id))}<button type="button" class="texto perigo" id="apagar">Apagar mídia</button>${pe('Salvar')}`,
      async f => { await api('publicacoes/mudar', {ids: [p.id], mudar: {nome: f.nome.value, categoria: f.categoria.value, link_id: num(f.link_id.value), ativa: f.ativa.checked}}); recado('Mídia salva') });
      $('#apagar', f).onclick = () => confirmar('Apagar esta mídia?', 'Ela não sai mais nos próximos posts.', 'Apagar', async () => { await api('publicacoes/mudar', {ids: [p.id], mudar: {apagada: true}}); recado('Mídia apagada') }) };
    return topo() + `<label class="soltar"><input type="file" id="arqs" accept="image/*,video/*" multiple>${icone('M12 16V5M7 10l5-5 5 5M5 19h14')}<b>Escolher fotos e vídeos</b><span>ou arraste para cá, quantos quiser</span></label><p id="subindo" class="frase" role="status" hidden></p>
    <div class="linha depois"><label class="marca"><input type="checkbox" id="album">Juntar tudo em um álbum</label><button class="texto" data-a="importar">Pegar do Telegram</button></div>` +
    (ps.length ? `<p class="frase">${plural(ps.length, 'mídia', 'mídias')}. Toque em uma para editar ou apagar.</p><div class="galeria">${ps.map(p => `<button class="peca ${p.ativa ? '' : 'off'}" data-a="abrir" data-id="${p.id}" aria-label="${e(p.nome)}">${p.tem_miniatura ? `<img loading="lazy" alt="" src="/api/publicacoes/${p.id}/miniatura">` : `<span>${e(p.nome)}</span>`}${p.estado === 'enviando' ? '<em>Enviando…</em>' : p.estado === 'erro' ? '<em class="ruim">Deu erro</em>' : p.ativa ? p.midias > 1 ? `<em>Álbum com ${p.midias}</em>` : '' : '<em>Desligada</em>'}</button>`).join('')}</div>` : '');
  },
  async copys() {
    const cs = await api('copys'); dados.copys = cs;
    const mudar = (ids, m) => api('copys/mudar', {ids: ids.map(Number), mudar: m});
    acoes.subir = () => {
      const f = janela(`<h2>Colocar copys</h2><p>Cole todas aqui. Entre uma e outra, deixe uma linha com <code>---</code></p>
      <textarea name="t" aria-label="Copys" placeholder="Primeira copy&#10;---&#10;Segunda copy&#10;---&#10;Terceira copy"></textarea><p id="conta-copys" class="frase" role="status">O link entra sozinho no final de cada uma.</p>
      ${opcoes(`<label class="campo"><span>Pegar de arquivos .txt</span><input type="file" id="arqs" accept=".txt,text/plain" multiple></label><label class="marca"><input type="checkbox" id="porlinha">Cada linha é uma copy</label><p>Para o link sair no meio do texto, escreva <code>{link}</code> no lugar. Para negrito, use <code>**palavra**</code>.</p>${campoCat('')}`)}${pe('Salvar copys')}`,
      async f => { const textos = partes(); if (!textos.length) throw Error('Cole pelo menos uma copy'); const r = await api('copys', {textos, categoria: f.categoria.value}); recado(`${plural(r.novas, 'copy salva', 'copys salvas')}${r.repetidas ? `. ${plural(r.repetidas, 'repetida ficou de fora', 'repetidas ficaram de fora')}` : ''}`) });
      const partes = () => f.t.value.replace(/\r/g, '').split($('#porlinha', f).checked ? /\n/ : /^[ \t]*-{3,}[ \t]*$/m).map(x => x.trim()).filter(Boolean);
      const contar = () => { const p = partes(), g = p.filter(x => x.length > 1000).length; $('#conta-copys', f).textContent = p.length ? `Encontrei ${plural(p.length, 'copy', 'copys')}.${g ? ` ${plural(g, 'é longa demais', 'são longas demais')} para sair junto com a foto e pode ir em mensagem separada.` : ''}` : 'O link entra sozinho no final de cada uma.' };
      f.t.oninput = $('#porlinha', f).onchange = contar;
      $('#arqs', f).onchange = async ev => { const t = await Promise.all([...ev.target.files].map(a => a.text())); f.t.value = [f.t.value.trim(), ...t.map(x => x.trim())].filter(Boolean).join($('#porlinha', f).checked ? '\n' : '\n---\n'); contar() };
    };
    acoes.abrir = (b, id) => { const c = cs.find(c => c.id == id), f = janela(`<h2>Editar copy</h2><textarea name="t" aria-label="Copy">${e(c.texto)}</textarea><label class="chave"><input type="checkbox" name="ativa" ${c.ativa ? 'checked' : ''}><span>Usar nos posts</span></label>${opcoes(campoCat(c.categoria))}<button type="button" class="texto perigo" id="apagar">Apagar copy</button>${pe('Salvar')}`, async f => { await mudar([id], {texto: f.t.value, categoria: f.categoria.value, ativa: f.ativa.checked}); recado('Copy salva') });
      $('#apagar', f).onclick = () => confirmar('Apagar esta copy?', 'Ela não sai mais nos próximos posts.', 'Apagar', async () => { await mudar([id], {apagada: true}); recado('Copy apagada') }) };
    acoes.escolher = () => { dados.escolher = !dados.escolher; sel.clear(); pintar() };
    acoes.cat = () => janela(`<h2>Assunto das copys marcadas</h2>${campoCat('')}${pe('Salvar')}`, async f => { await mudar([...sel], {categoria: f.categoria.value}); sel.clear() });
    acoes.apaga = () => confirmar('Apagar as marcadas?', `${plural(sel.size, 'copy não sai', 'copys não saem')} mais nos próximos posts.`, 'Apagar', async () => { await mudar([...sel], {apagada: true}); sel.clear(); recado('Apagado') });
    barraHtml = () => '<button data-a="cat">Mudar assunto</button><button data-a="apaga" class="perigo">Apagar</button>';
    const novas = cs.filter(c => !c.usos).length;
    return topo(cs.length ? '<button class="forte" data-a="subir">Colocar copys</button>' : '') + (cs.length ? `<p class="frase">${plural(cs.length, 'copy', 'copys')}, ${novas === cs.length ? 'todas novas' : `${novas} ainda não ${novas === 1 ? 'usada' : 'usadas'}`}. Toque em uma para editar.</p><div class="linha ferramentas">${campoBusca('Buscar copy')}<button data-a="escolher">${dados.escolher ? 'Cancelar' : 'Marcar várias'}</button>${dados.escolher ? '<label class="marca"><input type="checkbox" data-sel="*">Todas</label>' : ''}</div>
    <ul class="itens bloco">${cs.map(c => `<li class="item ${c.ativa ? '' : 'off'}" data-t="${e((c.texto + ' ' + c.categoria).toLowerCase())}">${dados.escolher ? caixa(c.id) : ''}<button data-a="abrir" data-id="${c.id}"><span class="copy">${e(c.texto)}</span><small>${c.ativa ? c.usos ? 'Já saiu' : '' : 'Desligada'}</small></button></li>`).join('')}</ul>`
    : vazio('Coloque suas copys', 'Pode colar as 100 de uma vez. O sistema escolhe uma para cada post, sem repetir no canal.', '<button class="forte grande" data-a="subir">Colocar copys</button>'));
  },
  async links() {
    const r = await api('links'); dados.links = r.links;
    const reservas = l => `<label class="campo"><span>Links reserva</span><textarea name="reservas" class="curta" placeholder="Um por linha">${e((l?.reservas || []).join('\n'))}</textarea><small>Se o de cima cair, entra o primeiro reserva que funcionar.</small></label>`;
    const ler2 = f => ({destino: f.destino.value, reservas: f.reservas.value.split('\n')});
    acoes.novo = () => { const f = janela(`<h2>Criar link</h2>${campo('slug', 'Nome no clickli', '', 'clickli.pro/<b id="ver">grupo-vip</b>', 'required pattern="[A-Za-z0-9_\\-]+" placeholder="grupo-vip"')}${campo('destino', 'Para onde leva', '', '', 'placeholder="t.me/seucanal"')}${reservas()}${opcoes('<label class="marca"><input type="checkbox" name="existente">Este nome já existe no clickli</label><label class="marca"><input type="checkbox" name="padrao">Usar como link principal</label>')}${pe('Criar link')}`,
      async f => { await api('links', {...ler2(f), slug: f.slug.value, nome: f.slug.value, existente: f.existente.checked, padrao: f.padrao.checked}); recado('Link criado') });
      f.slug.oninput = () => $('#ver', f).textContent = f.slug.value || 'grupo-vip'; f.existente.onchange = () => { f.destino.disabled = f.existente.checked; f.destino.placeholder = f.existente.checked ? 'Vou ler do clickli' : 't.me/seucanal' } };
    acoes.editar = (b, id) => { const l = r.links.find(l => l.id == id), f = janela(`<h2>${e(l.curto.replace(/^https?:\/\//, ''))}</h2>${campo('destino', 'Para onde leva', l.destino, '', 'required')}${reservas(l)}${opcoes(`${campo('nome', 'Nome no painel', l.nome, '', 'required')}<label class="marca"><input type="checkbox" name="padrao" ${l.padrao ? 'checked disabled' : ''}>Usar como link principal</label><div class="linha"><button type="button" id="conv">Usar nos agendamentos antigos</button><button type="button" class="texto perigo" id="tirar">Tirar do painel</button></div>`)}${pe('Salvar')}`,
      async f => { await api('links/' + id, {...ler2(f), nome: f.nome.value, padrao: f.padrao.checked}); recado('Link salvo') });
      $('#conv', f).onclick = () => janela(`<h2>Usar nos agendamentos antigos</h2>${campo('antigo', 'Link que está nas mensagens hoje', l.destino, `Vai virar ${e(l.curto)}`, 'required')}${pe('Trocar')}`, async f => { const x = await api(`links/${id}/converter`, {antigo: f.antigo.value}); recado(plural(x.trocados, 'agendamento atualizado', 'agendamentos atualizados')) });
      $('#tirar', f).onclick = () => confirmar('Tirar do painel?', 'O link continua no clickli, mas não troca mais sozinho se cair.', 'Tirar', async () => { await api('links/' + id, {apagar: true}) }) };
    acoes.ver = (b, id) => fazer(b, async () => { const x = await api(`links/${id}/verificar`, {}); recado(x.erro || ST[x.status][0], x.status === 'caiu'); pintar() });
    return topo(r.links.length ? '<button class="forte" data-a="novo">Criar outro link</button>' : '') + (r.api ? '' : '<div class="alerta"><p>Falta ligar o clickli para criar e trocar links.</p><button data-ir="ajustes">Ligar</button></div>') +
    (r.links.length ? r.links.map(l => { const t = r.trocas.find(t => t.link_id === l.id); return `<section class="bloco cartao-link"><div class="cabeca"><div><h2>${e(l.curto.replace(/^https?:\/\//, ''))}</h2><p>${st(l.status)}${l.padrao && r.links.length > 1 ? ', link principal' : ''}</p></div><div class="linha"><button data-a="editar" data-id="${l.id}">Editar</button><button data-a="ver" data-id="${l.id}">Verificar</button></div></div><p>Leva para <b>${e(l.destino.replace(/^https?:\/\//, ''))}</b></p>${l.status === 'caiu' && l.erro ? `<p class="erro">${e(l.erro)}</p>` : ''}<p class="${l.reservas.length ? 'dica' : 'st ruim'}">${l.reservas.length ? plural(l.reservas.length, 'reserva pronto', 'reservas prontos') : 'Sem reserva. Coloque pelo menos um.'}${t ? `${l.reservas.length ? '. ' : ' '}Trocado em ${quando(t.em)}` : ''}</p></section>` }).join('')
    : r.api ? vazio('Crie o link dos seus posts', 'Se ele cair, o painel troca sozinho pelo reserva. Os posts antigos continuam funcionando.', '<button class="forte grande" data-a="novo">Criar link</button>') : '');
  },
  async mais() {
    acoes.sair = async () => { await api('sair', {}); login() };
    return topo() + `<ul class="itens bloco menu">${[['historico', 'O que já foi postado e o que deu errado'], ['contas', 'Conectar ou trocar o número do Telegram'], ['ajustes', 'Clickli e regras dos posts'], ['repasses', 'Copiar mensagens de um canal para outro'], ['agendamentos', 'Mensagens criadas pelo bot']].map(([k, d]) => `<li class="item"><button data-ir="${k}"><span>${TELAS[k]}<small>${d}</small></span></button></li>`).join('')}<li class="item"><button class="perigo" data-a="sair"><span>Sair</span></button></li></ul>`;
  },
  async repasses() {
    const [rs, cs] = await Promise.all([api('repasses'), api('canais')]); const nome = id => cs.find(c => c.chat_id === id)?.titulo || id;
    const form = r => { const lista = (n, rot, marc, filtro) => { const base = cs.filter(filtro); marc.forEach(id => base.some(c => c.chat_id === id) || base.push({chat_id: id, titulo: nome(id)})); return `<label class="campo"><span>${rot}</span></label><div class="lista" style="margin:-12px 0 14px">${base.map(c => `<label><input type="checkbox" name="${n}" value="${e(c.chat_id)}" ${marc.includes(c.chat_id) ? 'checked' : ''}>${e(c.titulo)}</label>`).join('')}</div>` };
      janela(`<h2>${r ? e(r.id) : 'Novo repasse'}</h2>${r ? '' : campo('id', 'Nome', '', '', 'required maxlength="60"')}${lista('fontes', 'Copiar de', r?.fontes || [], () => true)}${lista('destinos', 'Enviar para', r?.destinos || [], c => c.pode)}${pe('Salvar repasse')}`,
      async f => { const v = n => $$(`[name=${n}]:checked`, f).map(x => x.value); await api('repasses', {id: r?.id || $('[name=id]', f).value, novo: !r, fontes: v('fontes'), destinos: v('destinos')}); recado('Repasse salvo') }) };
    acoes.novo = () => form(); acoes.editar = (b, i) => form(rs[i]);
    acoes.liga = (b, i) => fazer(b, async () => { await api('repasses', {id: rs[i].id, ativo: !rs[i].ativo}); pintar() }, rs[i].ativo ? 'Repasse pausado' : 'Repasse ligado');
    acoes.apagar = (b, i) => confirmar(`Apagar ${rs[i].id}?`, 'Os agendamentos ligados a este repasse também serão apagados. Não dá para desfazer.', 'Apagar', async () => { await api('repasses', {id: rs[i].id, apagar: true}) });
    return topo('<button class="forte" data-a="novo">Novo repasse</button>') + '<p>Copia na hora o que sai em um canal para outros. Filtros, marca d’água e substituições de texto continuam no bot do Telegram.</p>' +
    (rs.length ? `<div class="bloco rolar"><table><thead><tr><th>Nome</th><th>Copiar de</th><th>Enviar para</th><th></th></tr></thead>${rs.map((r, i) => `<tr><td><b>${e(r.id)}</b><br>${r.ativo ? '<span class="st bom">Ligado</span>' : '<span class="st meio">Pausado</span>'}</td><td>${r.fontes.map(x => e(nome(x))).join('<br>')}</td><td>${r.destinos.map(x => e(nome(x))).join('<br>')}</td><td><button data-a="editar" data-id="${i}">Editar</button> <button data-a="liga" data-id="${i}">${r.ativo ? 'Pausar' : 'Ligar'}</button> <button class="perigo" data-a="apagar" data-id="${i}">Apagar</button></td></tr>`).join('')}</table></div>` : vazio('Nenhum repasse', 'Crie um para copiar mensagens de um canal para outro automaticamente.'));
  },
  async agendamentos() {
    const as = await api('agendamentos'), ids = () => [...sel].map(Number);
    acoes.liga = b => fazer(b, async () => { await api('agendamentos', {ids: ids(), ativo: true}); sel.clear(); pintar() }, 'Agendamentos ligados');
    acoes.desliga = b => fazer(b, async () => { await api('agendamentos', {ids: ids(), ativo: false}); sel.clear(); pintar() }, 'Agendamentos pausados');
    acoes.apaga = () => confirmar('Apagar agendamentos?', `${plural(sel.size, 'agendamento será apagado', 'agendamentos serão apagados')} de vez.`, 'Apagar', async () => { await api('agendamentos', {ids: ids(), apagar: true}); sel.clear() });
    barraHtml = () => '<button data-a="liga">Ligar</button><button data-a="desliga">Pausar</button><button class="perigo" data-a="apaga">Apagar</button>';
    return topo(as.length ? campoBusca('Buscar agendamento') : '') + '<p>Mensagens com texto fixo criadas pelo bot no Telegram. Se um canal já está no automático, pause aqui o que for parecido para não sair em dobro.</p>' +
    (as.length ? `<div class="bloco rolar"><table><thead><tr><th><input type="checkbox" data-sel="*" aria-label="Selecionar todos"></th><th>Quando</th><th>Mensagem</th><th>Repasses</th></tr></thead><tbody>${as.map(a => `<tr data-t="${e((a.texto + a.repasses).toLowerCase())}"><td>${caixa(a.id)}</td><td>${e(a.quando)}<br>${a.ativo ? '<span class="st bom">Ligado</span>' : '<span class="st meio">Pausado</span>'}</td><td><div class="copy">${e(a.texto) || '(só mídia)'}</div></td><td>${a.repasses.map(e).join('<br>')}</td></tr>`).join('')}</tbody></table></div>` : vazio('Nenhum agendamento', 'Os agendamentos criados pelo bot aparecem aqui.'));
  },
  async historico() {
    const h = await api('historico' + (dados.prob ? '?problemas=1' : '')); acoes.filtro = () => { dados.prob = !dados.prob; pintar() };
    return topo(`<button data-a="filtro">${dados.prob ? 'Ver todos' : 'Só o que deu errado'}</button>`) + (h.length ? `<ul class="itens bloco historico">${h.map(p => `<li class="item"><b>${quando(p.em)}</b><span>${e(p.titulo)}<small class="copy">${e(p.erro || p.copy)}</small></span>${st(p.status)}</li>`).join('')}</ul>` : vazio(dados.prob ? 'Nada deu errado' : 'Nada postado ainda', dados.prob ? 'Todos os posts saíram.' : 'Os posts aparecem aqui depois de sair.'));
  },
  async contas() {
    contas = await api('contas');
    const codigo = (c, senha) => setTimeout(() => janela(`<h2>${senha ? 'Senha de duas etapas' : 'Código do Telegram'}</h2><p>${senha ? 'Esta conta tem verificação em duas etapas.' : 'O Telegram mandou um código para o aplicativo ou por SMS.'}</p><label class="campo"><span>${senha ? 'Senha' : 'Código'}</span><input name="v" ${senha ? 'type="password"' : 'inputmode="numeric"'} autocomplete="off" required></label>${pe('Conectar')}`,
      async f => { const r = await api('contas/codigo', {conta: c, [senha ? 'senha' : 'codigo']: f.v.value}); if (r.precisa_senha) return codigo(c, true); conta = c; guardar('conta', c); recado('Conta conectada'); await iniciar() })); 
    const conectar = t => janela(`<h2>Conectar conta</h2>${campo('telefone', 'Número com país e DDD', t || '', 'Ex.: 55 11 99999 9999', 'required inputmode="tel"')}${pe('Receber código')}`, async f => { const r = await api('contas/iniciar', {telefone: f.telefone.value}); if (!r.conectada) codigo(r.conta); else recado('Conta conectada') });
    acoes.nova = () => conectar(); acoes.re = (b, id) => conectar(id);
    return topo('<button class="forte" data-a="nova">Conectar conta</button>') + (contas.length ? `<div class="bloco rolar"><table>${contas.map(c => `<tr><td><b>+${e(c.conta.replace('+', ''))}</b></td><td>${c.ligada ? '<span class="st bom">Conectada</span>' : '<span class="st ruim">Desconectada</span>'}</td><td>${c.ligada ? '' : `<button data-a="re" data-id="${e(c.conta)}">Reconectar</button>`}</td></tr>`).join('')}</table></div>` : vazio('Nenhuma conta conectada', 'Conecte a conta do Telegram que administra os seus canais.'));
  },
  async ajustes() {
    const a = await api('ajustes'), op = (n, v, t) => `<option value="${v}" ${a[n] === v ? 'selected' : ''}>${t}</option>`, n = (k, r, d, x) => campo(k, r, a[k], d, `type="number" required ${x}`);
    const esc = (k, r, ...os) => `<label class="campo"><span>${r}</span><select name="${k}">${os.map(([v, t]) => op(k, v, t)).join('')}</select></label>`;
    return topo() + `<form id="aj" class="bloco"><h2>Clickli</h2><label class="campo"><span>Chave da API</span><input type="password" name="clickli_chave" autocomplete="off" placeholder="${a.tem_chave ? 'Já está salva' : 'Cole a chave aqui'}"><small>${a.tem_chave ? 'Preencha só se quiser trocar.' : 'Você pega essa chave no clickli.'}</small></label>
    <h2>Posts</h2>${esc('copys_acabaram', 'Quando as copys acabarem', ['parar', 'Parar e me avisar'], ['recomecar', 'Começar de novo pelas mais antigas'])}${esc('midia_regra', 'A mesma mídia pode sair em outro canal', ['rodada', 'Na próxima volta da fila'], ['dia', 'Só no dia seguinte'], ['livre', 'A qualquer momento'])}
    ${opcoes(`${esc('copys_escopo', 'Não repetir a copy', ['canal', 'No mesmo canal'], ['todos', 'Em nenhum canal'])}${esc('midias_acabaram', 'Se faltar mídia', ['parar', 'Não postar e me avisar'], ['texto', 'Postar só o texto'])}${n('aviso_estoque', 'Avisar quando restarem quantas copys', '', 'min="0" max="500"')}<div class="dupla">${n('atraso_min', 'Espera mínima entre posts (s)', '', 'min="1" max="600"')}${n('atraso_max', 'Espera máxima (s)', '', 'min="1" max="600"')}</div>${n('variacao_min', 'Atrasar cada post em até (minutos)', 'Deixe 0 para seguir a fila certinho.', 'min="0" max="25"')}${n('intervalo_links', 'Verificar os links a cada (minutos)', '', 'min="3" max="1440"')}${campo('clickli_url', 'Endereço do clickli', a.clickli_url, '', 'required')}<label class="marca"><input type="checkbox" name="previa_link" ${a.previa_link ? 'checked' : ''}>Mostrar prévia do link nos posts sem foto</label>`)}
    <button class="forte grande">Salvar</button></form>`;
  }
};
const depois = {
  inicio() {}, copys: ligarBusca, agendamentos: ligarBusca,
  midias() {
    const i = $('#arqs'), s = $('.soltar'), vai = fs => { const a = [...fs].filter(x => /^(image|video)\//.test(x.type)), album = $('#album').checked; if (!a.length) return; if (album && a.length > 10) return recado('Um álbum pode ter até 10 arquivos', true); i.disabled = true; subirMidias(a, album) };
    i.onchange = () => vai(i.files); s.ondragover = ev => { ev.preventDefault(); s.classList.add('cima') }; s.ondragleave = () => s.classList.remove('cima'); s.ondrop = ev => { ev.preventDefault(); s.classList.remove('cima'); vai(ev.dataTransfer.files) };
    if (dados.pubs.some(p => p.estado === 'enviando')) { const g = geracao; setTimeout(() => g === geracao && tela === 'midias' && !$('#janela').open && !$('#arqs')?.disabled && pintar(), 3000) }
  },
  ajustes() { $('#aj').addEventListener('invalid', ev => ev.target.closest('details')?.setAttribute('open', ''), true); $('#aj').onsubmit = ev => { ev.preventDefault(); const f = ev.target, d = {}; for (const k of ['copys_escopo', 'copys_acabaram', 'midias_acabaram', 'midia_regra', 'clickli_url', 'clickli_chave']) d[k] = f[k].value; for (const k of ['aviso_estoque', 'atraso_min', 'atraso_max', 'variacao_min', 'intervalo_links']) d[k] = +f[k].value; d.previa_link = f.previa_link.checked; const chave = !!d.clickli_chave;
    fazer(ev.submitter, async () => { await api('ajustes', d); if (chave) { try { await api('clickli/testar', {}); recado('Clickli ligado') } catch (x) { recado('Salvei, mas o clickli não respondeu: ' + x.message, true) } } else recado('Ajustes salvos'); pintar() }) } }
};
setInterval(() => tela === 'inicio' && conta && $('main') && !$('#janela').open && !document.hidden && pintar(), 30000);
iniciar().catch(x => { if (!$('form')) { login(); if (x.message !== 'Entre de novo') recado(x.message, true) } });
