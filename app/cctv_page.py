"""CCTV 웹 뷰어 화면(로그인 창 + 반응형 뷰어).

외부 CSS·JS 없이 한 파일로 끝나게 해서 폰 브라우저에서도 가볍게 뜨도록 했다.

화면은 폰 앱(`초경량 CCTV`)과 같은 밝은 흰색 카드 UI 로 맞췄다 — 같은 버튼 이름·
같은 색(파랑 강조·빨강 중지·호박색 플래시), 데스크톱은 왼쪽 영상 + 오른쪽 제어판,
폰은 위 영상 + 아래 2열 버튼.

JS 는 옛 브라우저(안드로이드 4.4 WebView·구형 삼성 인터넷)에서도 돌도록
fetch/Promise 없이 XMLHttpRequest + 콜백만 쓴다. 스크립트가 어떤 이유로 멈춰도
`연결 확인 중` 에서 조용히 멈추지 않고, 화면에 원인을 띄운다(`bootMsg`,`errBar`).
"""
from __future__ import annotations

LOGIN_HTML = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
<meta name="robots" content="noindex, nofollow">
<meta name="theme-color" content="#ffffff">
<title>초경량 CCTV · 로그인</title>
<style>
  :root { color-scheme: light; }
  * { box-sizing: border-box; }
  body {
    margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
    background: #f5f7fa; color: #111827;
    font-family: -apple-system, BlinkMacSystemFont, "Malgun Gothic", "Apple SD Gothic Neo", sans-serif;
    padding: 24px;
  }
  .card {
    width: 100%; max-width: 360px; background: #fff; border: 1px solid #e5e7eb;
    border-radius: 16px; padding: 26px 22px; box-shadow: 0 12px 34px rgba(17,24,39,.08);
  }
  h1 { font-size: 19px; margin: 0 0 6px; letter-spacing: -.3px; }
  p.sub { margin: 0 0 20px; font-size: 13px; color: #4b5563; line-height: 1.5; }
  label { display: block; font-size: 12px; color: #4b5563; font-weight: 700; margin: 14px 0 6px; }
  input {
    width: 100%; padding: 13px 14px; font-size: 16px; border-radius: 10px;
    border: 1px solid #cbd5e1; background: #fff; color: #111827; outline: none;
  }
  input:focus { border-color: #2563eb; box-shadow: 0 0 0 3px rgba(37,99,235,.15); }
  button {
    width: 100%; margin-top: 20px; padding: 14px; font-size: 16px; font-weight: 800;
    border: 0; border-radius: 10px; background: #2563eb; color: #fff; cursor: pointer;
  }
  button:active { background: #1d4ed8; }
  .err {
    margin-top: 16px; padding: 11px 13px; border-radius: 10px; font-size: 13px; line-height: 1.45;
    background: #fef2f2; border: 1px solid #fecaca; color: #b91c1c;
  }
  .lock { font-size: 22px; margin-bottom: 10px; }
</style>
</head>
<body>
  <form class="card" method="post" action="/cctv/login">
    <div class="lock">🔒</div>
    <h1>초경량 CCTV</h1>
    <p class="sub">이 화면은 비밀번호를 아는 사람만 볼 수 있습니다.</p>
    <label for="u">아이디</label>
    <input id="u" name="username" type="text" value="admin" autocomplete="username" autocapitalize="off">
    <label for="p">비밀번호</label>
    <input id="p" name="password" type="password" autocomplete="current-password" autofocus required>
    <button type="submit">들어가기</button>
    __ERROR__
  </form>
</body>
</html>
"""


VIEWER_HTML = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex, nofollow">
<meta name="theme-color" content="#ffffff">
<title>초경량 CCTV</title>
<style>
  :root {
    color-scheme: light;
    --bg: #f5f7fa; --card: #ffffff; --text: #111827; --muted: #4b5563; --hint: #9ca3af;
    --line: #e5e7eb; --line2: #cbd5e1;
    --accent: #2563eb; --accent-dark: #1d4ed8;
    --stop: #dc2626; --stop-dark: #b91c1c;
    --ok: #15803d; --warn: #b45309;
    --flash: #d97706; --flash-dark: #b45309;
    --cam-back: #0f766e; --cam-front: #7c3aed;
    --stage-bg: #111827;
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  html, body { min-height: 100%; }
  body {
    margin: 0; background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Malgun Gothic", "Apple SD Gothic Neo", sans-serif;
    font-size: 14px; line-height: 1.4;
  }
  .wrap { max-width: 1240px; margin: 0 auto; padding: 10px 12px 26px; }

  /* ---- 상단: 제목 · 상태 1줄 · 메뉴 ---- */
  header { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 2px 0 8px; }
  header h1 { font-size: 17px; margin: 0; font-weight: 800; letter-spacing: -.4px; white-space: nowrap; }
  .ver { font-size: 11px; font-weight: 700; color: var(--muted); background: #eef2f7; border-radius: 999px; padding: 2px 7px; }
  .spacer { flex: 1; }

  .card { background: var(--card); border: 1px solid var(--line); border-radius: 14px; }
  .chip {
    background: #fff; border: 1px solid var(--line2); color: var(--muted); border-radius: 10px;
    padding: 7px 11px; font-size: 12.5px; font-weight: 700; cursor: pointer; white-space: nowrap;
  }
  .chip.on { background: #e8efff; border-color: #9dbcff; color: var(--accent-dark); }
  .chip:active { background: #eef2f7; }
  header form { margin: 0; }

  .status {
    display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
    padding: 8px 11px; margin-bottom: 8px; font-size: 13px; font-weight: 700;
  }
  .status .sep { color: var(--hint); font-weight: 400; }
  .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--hint); display: inline-block; flex: 0 0 auto; }
  .dot.on { background: var(--accent); }
  .dot.off { background: var(--stop); }
  .dot.err { background: var(--warn); }
  .ind { display: inline-flex; align-items: center; gap: 3px; font-size: 11.5px; font-weight: 700; color: var(--muted); }
  .ind .d { width: 8px; height: 8px; border-radius: 50%; background: var(--stop); display: inline-block; }
  .ind .d.on { background: var(--ok); }
  .bat { font-size: 12px; font-weight: 700; color: var(--muted); }

  /* 기기 선택 탭 */
  .tabs { display: flex; gap: 8px; overflow-x: auto; padding: 0 0 8px; -webkit-overflow-scrolling: touch; }
  .tabs::-webkit-scrollbar { display: none; }
  .tab {
    display: inline-flex; align-items: center; gap: 6px; flex: 0 0 auto; cursor: pointer;
    background: #fff; border: 1px solid var(--line2); color: var(--muted);
    border-radius: 999px; padding: 8px 12px; font-size: 13px; font-weight: 700; white-space: nowrap;
  }
  .tab.on { background: #e8efff; border-color: #9dbcff; color: var(--accent-dark); }

  /* ---- 본문: 데스크톱 좌우 2단 / 폰 위아래 ---- */
  main { display: grid; grid-template-columns: minmax(0, 1.5fr) minmax(300px, 1fr); gap: 12px; align-items: start; }
  @media (max-width: 860px) { main { grid-template-columns: 1fr; } }
  .col { display: flex; flex-direction: column; gap: 10px; min-width: 0; }

  .stage {
    position: relative; width: 100%; background: var(--stage-bg); border-radius: 14px; overflow: hidden;
    border: 1px solid var(--line); min-height: 220px;
    display: flex; align-items: center; justify-content: center;
  }
  /* 회전(90°/270°)에서도 잘리지 않게 JS 가 폭·높이(px)와 stage 높이를 맞춰 준다. */
  .stage img { display: block; transform-origin: center center; transition: transform .18s ease; }
  .stage .hint {
    position: absolute; inset: 0; display: flex; flex-direction: column; gap: 8px;
    align-items: center; justify-content: center; text-align: center; padding: 20px;
    color: #d1d5db; font-size: 13px; line-height: 1.6; background: var(--stage-bg);
  }
  .stage .hint b { color: #f3f4f6; font-size: 14px; }

  /* 한눈에 보기(그리드) */
  .gridview { display: none; gap: 8px; grid-template-columns: 1fr; }
  .gridview.show { display: grid; }
  @media (min-width: 700px) { .gridview.show { grid-template-columns: 1fr 1fr; } }
  .tile {
    position: relative; background: var(--stage-bg); border: 1px solid var(--line); border-radius: 12px;
    overflow: hidden; aspect-ratio: 4 / 3; min-height: 180px;
  }
  .tile img { width: 100%; height: 100%; object-fit: contain; display: block; cursor: pointer; transition: transform .18s ease; }
  .tile .tlabel {
    position: absolute; left: 0; right: 0; bottom: 0; padding: 6px 9px; font-size: 12px; font-weight: 700;
    background: linear-gradient(transparent, rgba(0,0,0,.72)); color: #f3f4f6;
  }
  body.grid .stage, body.grid .right { display: none; }

  /* ---- 제어판 ---- */
  .shoot {
    width: 100%; padding: 15px 12px; font-size: 16px; font-weight: 800; color: #fff;
    background: var(--stop); border: 1px solid var(--stop); border-radius: 13px; cursor: pointer;
  }
  .shoot:active { background: var(--stop-dark); }
  .shoot.paused { background: var(--accent); border-color: var(--accent); }
  .shoot.paused:active { background: var(--accent-dark); }
  .note { margin: 6px 2px 2px; font-size: 11.5px; color: var(--muted); line-height: 1.45; }

  .btns { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 8px; }
  .btn {
    padding: 13px 8px; min-height: 46px; font-size: 14px; font-weight: 700; cursor: pointer;
    background: #fff; color: var(--text); border: 1px solid var(--line2); border-radius: 12px;
    display: flex; align-items: center; justify-content: center; gap: 5px;
  }
  .btn:active { background: #eef2f7; }
  .btn.on { background: var(--accent); border-color: var(--accent); color: #fff; }
  .btn.on:active { background: var(--accent-dark); }
  .btn.front { background: var(--cam-front); border-color: var(--cam-front); color: #fff; }
  .btn.back { background: var(--cam-back); border-color: var(--cam-back); color: #fff; }
  .btn.flashon { background: var(--flash); border-color: var(--flash); color: #fff; }
  .btn:disabled { opacity: .5; cursor: default; }
  .btn:disabled:active { background: #fff; }

  .q3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; margin-top: 8px; }

  .fpsbox { padding: 9px 10px 10px; margin-top: 10px; }
  .fpshead { display: flex; align-items: center; gap: 6px; font-size: 12.5px; font-weight: 700; color: var(--muted); }
  .fpshead .val { color: var(--text); font-size: 13.5px; }
  .fpsrow { display: grid; grid-template-columns: repeat(6, 1fr); gap: 6px; margin-top: 8px; }
  .fpsrow button {
    padding: 9px 0; font-size: 13px; font-weight: 700; cursor: pointer;
    background: #fff; color: var(--text); border: 1px solid var(--line2); border-radius: 9px;
  }
  .fpsrow button.on { background: var(--accent); border-color: var(--accent); color: #fff; }

  /* 기기 정보 · 오류 한 줄 */
  .meta { display: flex; flex-wrap: wrap; gap: 4px 10px; padding: 9px 11px; font-size: 11.5px; color: var(--muted); }
  .meta b { color: var(--text); font-weight: 700; }
  .errbar {
    display: none; margin-top: 8px; padding: 10px 12px; border-radius: 11px; font-size: 12.5px;
    font-weight: 700; background: #fffbeb; border: 1px solid #fcd34d; color: #92400e; line-height: 1.5;
  }
  .bootmsg {
    display: none; margin-top: 8px; padding: 12px 13px; font-size: 12.5px; line-height: 1.55;
    background: #fef2f2; border: 1px solid #fecaca; color: #b91c1c;
  }

  /* ---- 하단 접이식 카드 ---- */
  .bottom { display: flex; flex-direction: column; gap: 10px; margin-top: 12px; }
  details.card { padding: 11px 13px; }
  details.card > summary {
    cursor: pointer; font-size: 13.5px; font-weight: 700; color: var(--text); list-style: none;
  }
  details.card > summary::-webkit-details-marker { display: none; }
  details.card > summary::after { content: " ▾"; color: var(--hint); }
  details.card[open] > summary::after { content: " ▴"; }
  .card p { margin: 10px 0; font-size: 12.5px; color: var(--muted); line-height: 1.55; }
  .card input {
    width: 100%; padding: 11px 12px; font-size: 15px; border-radius: 9px; margin-bottom: 8px;
    border: 1px solid var(--line2); background: #fff; color: var(--text);
  }
  .row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 12.5px; color: var(--muted); }
  .row .val { color: var(--text); font-weight: 700; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .msg { font-size: 12.5px; margin-top: 8px; min-height: 16px; color: var(--ok); }
  .msg.err { color: var(--stop); }
  .act {
    padding: 10px 13px; font-size: 13px; font-weight: 700; cursor: pointer;
    border: 1px solid var(--line2); background: #fff; color: var(--text); border-radius: 9px;
  }
  .act:active { background: #eef2f7; }
  .act.primary { background: var(--accent); border-color: var(--accent); color: #fff; }

  /* 폰에 저장된 녹화(구간) 목록·재생 */
  .reclist {
    display: grid; grid-template-columns: 1fr 1fr; gap: 6px;
    max-height: 280px; overflow-y: auto; -webkit-overflow-scrolling: touch;
  }
  @media (max-width: 430px) { .reclist { grid-template-columns: 1fr; } }
  .recitem {
    text-align: left; padding: 8px 9px; font-size: 12.5px; border-radius: 10px;
    border: 1px solid var(--line); background: #fff; color: var(--text); line-height: 1.45;
  }
  .recitem.on { border-color: var(--accent); background: #eef4ff; }
  .recitem .recopen {
    display: block; width: 100%; text-align: left; background: none; border: 0;
    color: inherit; padding: 0; font: inherit; cursor: pointer;
  }
  .recitem .rt { font-weight: 700; font-size: 13px; }
  .recitem .rm { color: var(--muted); font-size: 11.5px; }
  .recitem .recacts { display: flex; gap: 6px; margin-top: 6px; }
  .recitem .recacts button {
    flex: 1; padding: 6px 8px; font-size: 11.5px; font-weight: 700; border-radius: 7px; cursor: pointer;
    border: 1px solid var(--line2); background: #fff; color: var(--text);
  }
  .recitem .recacts button.dl { color: var(--accent-dark); }
  .recitem .recacts button.del { color: var(--stop); }
  .recstage {
    background: var(--stage-bg); border-radius: 10px; overflow: hidden; margin-top: 10px;
    display: flex; align-items: center; justify-content: center; min-height: 160px;
  }
  .recstage img { display: block; max-width: 100%; max-height: 62vh; }
  #recSeek { accent-color: var(--accent); height: 26px; flex: 1; }

  body.fullscreen .stage { position: fixed; inset: 0; z-index: 50; border-radius: 0; border: 0; }
  body.fullscreen .stage img { height: auto; object-fit: contain; }
  body.fullscreen .stage .hint { background: #000; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>📷 초경량 CCTV</h1>
    <span class="ver">웹 뷰어</span>
    <span class="spacer"></span>
    <button class="chip" id="btnGrid" type="button">▦ 한눈에 보기</button>
    <form method="post" action="/cctv/logout"><button class="chip" type="submit">로그아웃</button></form>
  </header>

  <div class="card status">
    <span class="dot" id="dot"></span>
    <span id="shootState">대기</span>
    <span class="sep">·</span>
    <span id="conn">연결 확인 중</span>
    <span class="sep">·</span>
    <span id="fpsState">-</span>
    <span class="spacer"></span>
    <span class="ind"><span class="d" id="indShoot"></span>촬영</span>
    <span class="ind"><span class="d" id="indPrev"></span>미리보기</span>
    <span class="ind"><span class="d" id="indFlash"></span>플래시</span>
    <span class="bat" id="battery">-</span>
  </div>

  <noscript>
    <div class="card bootmsg" style="display:block">이 브라우저에서 JavaScript 가 꺼져 있어 실시간 화면을 볼 수 없습니다. 브라우저 설정에서 JavaScript 를 켠 뒤 다시 열어 주세요.</div>
  </noscript>

  <div class="tabs" id="devTabs"></div>

  <main>
    <section class="col left">
      <div class="stage" id="stage">
        <img id="video" alt="카메라 영상">
        <div class="hint" id="hint">
          <b id="hintTitle">카메라 연결을 기다리는 중…</b>
          <span id="hintBody">폰에서 ‘초경량 CCTV’ 앱을 켜고 [▶ 촬영 시작]을 누르면 영상이 나타납니다.</span>
        </div>
      </div>

      <div class="gridview" id="grid"></div>

      <div class="card meta">
        <span>기기 <b id="devname">-</b></span>
        <span>화질 <b id="quality">-</b></span>
        <span>카메라 <b id="camstat">-</b></span>
        <span>플래시 <b id="flash">-</b></span>
        <span>화면 <b id="screen">-</b></span>
        <span>앱 <b id="appv">-</b></span>
        <span>영상 <b id="lastframe">-</b></span>
        <span id="streamState">-</span>
      </div>

      <div class="card bootmsg" id="bootMsg">
        화면 스크립트를 불러오지 못했습니다. 새로 고침(↻)해 보시고, 계속되면 브라우저를 최신으로 바꿔 주세요.
      </div>
      <div class="card errbar" id="errBar"></div>
    </section>

    <section class="col right">
      <button id="btnShoot" class="shoot" type="button">⏹ 촬영 중지</button>
      <p class="note" id="shootNote">폰이 이 화면으로 영상을 보내고 있습니다. 중지하면 데이터·배터리를 아낍니다(폰 녹화는 계속).</p>

      <div class="btns">
        <button id="btnCamera" class="btn" type="button" title="전면/후면 바꾸기">📷 후면</button>
        <button id="btnFlash" class="btn" type="button" title="플래시 켜기/끄기">🔦 플래시 끔</button>
        <button id="btnFull" class="btn" type="button">⛶ 전체</button>
        <button id="btnRotate" class="btn" type="button" title="누를 때마다 시계 방향으로 90도 회전">🔄 0°</button>
        <button id="btnReload" class="btn" type="button" title="영상을 다시 붙입니다">↻ 다시 연결</button>
        <button id="btnSnap" class="btn" type="button">💾 스냅샷</button>
      </div>

      <div class="q3">
        <button class="btn" data-cmd="quality_low" id="btnQLow" type="button">낮음</button>
        <button class="btn" data-cmd="quality_mid" id="btnQMid" type="button">중간</button>
        <button class="btn" data-cmd="quality_high" id="btnQHigh" type="button">높음</button>
      </div>

      <div class="card fpsbox">
        <div class="fpshead">
          <span>🎞 초당 프레임</span>
          <span class="val" id="fpsNow">-</span>
          <span class="spacer"></span>
          <button class="chip" id="fpsPrev" type="button" title="한 단계 낮추기">◀</button>
          <button class="chip" id="fpsNext" type="button" title="한 단계 높이기">▶</button>
        </div>
        <div class="fpsrow" id="fpsRow">
          <button data-fps="1" type="button">1</button>
          <button data-fps="2" type="button">2</button>
          <button data-fps="3" type="button">3</button>
          <button data-fps="5" type="button">5</button>
          <button data-fps="8" type="button">8</button>
          <button data-fps="10" type="button">10</button>
        </div>
      </div>
    </section>
  </main>

  <section class="bottom">
    <details class="card" id="recDetails">
      <summary>🎞 저장한 영상 · 녹화 보기 (폰에 저장된 영상 · 소리)</summary>
      <p>폰 저장소에 쌓인 녹화입니다. 구간을 고르면 폰이 그 구간을 보내 주고, 사진과 소리를 맞춰 재생합니다. 각 구간의 <b>⬇ 내려받기</b>(zip)와 <b>🗑 지우기</b>(폰에서 삭제)도 여기서 할 수 있습니다.</p>
      <div class="row" style="margin-bottom:8px">
        <button class="act" id="btnRecReload" type="button">↻ 목록 새로 고침</button>
        <span class="val" id="recInfo">-</span>
      </div>
      <div class="reclist" id="recList"></div>
      <div id="recPlayer" style="display:none">
        <div class="recstage"><img id="recFrame" alt="녹화 화면"></div>
        <div class="row" style="margin-top:8px; gap:8px">
          <button class="act primary" id="btnRecPlay" type="button">▶ 재생</button>
          <input type="range" id="recSeek" min="0" max="1000" step="1" value="0">
          <span class="val mono" id="recTime">0:00 / 0:00</span>
        </div>
        <audio id="recAudio" preload="auto" controls style="width:100%;margin-top:8px;display:none"></audio>
        <div class="msg" id="recMsg"></div>
      </div>
    </details>

    <details class="card">
      <summary>⚙️ 서버·보안 설정 (비밀번호 · 카메라 토큰)</summary>
      <p>카메라 토큰은 폰 앱의 ‘카메라 토큰’ 칸에 넣는 값입니다. 바꾸면 폰 앱에도 새 값을 넣어야 합니다.</p>
      <div class="row" style="margin-bottom:10px">
        <span>현재 토큰</span>
        <span class="mono val" id="tokenHint">-</span>
      </div>
      <input id="newpw" type="password" placeholder="새 뷰어 비밀번호 (6자 이상)" autocomplete="new-password">
      <input id="newpw2" type="password" placeholder="새 비밀번호 한 번 더" autocomplete="new-password">
      <div class="row">
        <button class="act primary" id="btnSavePw" type="button">비밀번호 변경</button>
        <button class="act" id="btnNewToken" type="button">카메라 토큰 재발급</button>
      </div>
      <div class="msg" id="setMsg"></div>
    </details>
  </section>
</div>

<script>
/* 화면 스크립트가 어떤 이유로 멈춰도 '연결 확인 중'에서 조용히 끝나지 않게 하는 안내.
   (스크립트 자체가 구문 오류로 실행되지 않는 경우까지 잡는다) */
window.__cctvReady = false;
window.addEventListener('load', function () {
  setTimeout(function () {
    if (window.__cctvReady) return;
    var box = document.getElementById('bootMsg');
    if (box) box.style.display = 'block';
  }, 2500);
});
</script>

<script>
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var streamImg = $('video');
  var hint = $('hint');
  var qualityText = { low: '낮음', mid: '중간', high: '높음' };
  var FPS_LIST = [1, 2, 3, 5, 8, 10];

  window.__cctvReady = true;

  // ---- 서버 호출 (옛 브라우저 포함: fetch/Promise 없이 XHR) -----------------
  var serverOk = true;

  function showProblem(text) {
    var msg = String(text || '알 수 없는 오류');
    serverOk = false;
    var dot = $('dot');
    if (dot) dot.className = 'dot err';
    var conn = $('conn');
    if (conn) conn.textContent = '연결 오류';
    var bar = $('errBar');
    if (bar) {
      bar.textContent = '⚠ ' + msg + ' — 잠시 뒤 자동으로 다시 시도합니다.';
      bar.style.display = 'block';
    }
    if (hint) {
      hint.style.display = 'flex';
      var title = $('hintTitle');
      var body = $('hintBody');
      if (title) title.textContent = '서버와 연결하지 못했습니다';
      if (body) body.textContent = msg;
    }
  }

  function clearProblem() {
    if (serverOk) return;
    serverOk = true;
    var bar = $('errBar');
    if (bar) { bar.style.display = 'none'; bar.textContent = ''; }
  }

  function api(method, path, body, onOk, onErr) {
    var xhr = new XMLHttpRequest();
    var done = false;
    function fail(message) {
      if (done) return;
      done = true;
      if (onErr) onErr(message);
    }
    try { xhr.open(method, path, true); }
    catch (e) { fail('요청을 보내지 못했습니다.'); return; }
    xhr.setRequestHeader('Accept', 'application/json');
    if (body !== null && body !== undefined) xhr.setRequestHeader('Content-Type', 'application/json');
    try { xhr.timeout = 20000; } catch (e) {}
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4 || done) return;
      done = true;
      if (xhr.status === 401) { location.href = '/cctv'; return; }
      var data = null;
      try { data = xhr.responseText ? JSON.parse(xhr.responseText) : null; } catch (e) { data = null; }
      if (xhr.status >= 200 && xhr.status < 300) {
        if (onOk) onOk(data || {});
        return;
      }
      var msg = data && (data.detail || data.message);
      if (msg && typeof msg !== 'string') msg = '요청을 처리하지 못했습니다.';
      if (onErr) onErr(msg || ('서버가 응답하지 않습니다. (HTTP ' + xhr.status + ')'));
    };
    xhr.onerror = function () { fail('서버에 연결하지 못했습니다. 인터넷 연결을 확인해 주세요.'); };
    xhr.ontimeout = function () { fail('서버 응답이 늦습니다. 잠시 뒤 다시 시도해 주세요.'); };
    try { xhr.send(body === null || body === undefined ? null : JSON.stringify(body)); }
    catch (e) { fail('요청을 보내지 못했습니다.'); }
  }

  function getJson(path, onOk, onErr) {
    api('GET', path + (path.indexOf('?') >= 0 ? '&' : '?') + '_=' + Date.now(), null, onOk, onErr);
  }

  function postJson(path, body, onOk, onErr) {
    api('POST', path, body || {}, onOk, onErr);
  }

  window.onerror = function (message, source, line) {
    showProblem('화면 스크립트 오류: ' + message + (line ? (' (' + line + '행)') : ''));
    return false;
  };

  // 옛 브라우저용 조그만 도우미들
  var raf = window.requestAnimationFrame
    ? function (cb) { return window.requestAnimationFrame(cb); }
    : function (cb) { return setTimeout(cb, 16); };
  var caf = window.cancelAnimationFrame
    ? function (id) { window.cancelAnimationFrame(id); }
    : function (id) { clearTimeout(id); };

  function setBodyClass(name, on) {
    var body = document.body;
    if (body.classList && body.classList.toggle) { body.classList.toggle(name, !!on); return; }
    var parts = String(body.className || '').split(' ');
    var out = [];
    for (var i = 0; i < parts.length; i++) {
      if (parts[i] && parts[i] !== name) out.push(parts[i]);
    }
    if (on) out.push(name);
    body.className = out.join(' ');
  }

  function esc(text) {
    return String(text == null ? '' : text)
      .split('&').join('&amp;').split('<').join('&lt;').split('>').join('&gt;')
      .split('"').join('&quot;').split("'").join('&#39;');
  }

  function saveSelected(key) {
    try { localStorage.setItem('cctv-device', key || ''); } catch (e) {}
  }

  // ---- 기기 목록·선택 -----------------------------------------------------
  var devices = [];          // /api/cctv/devices 결과
  var selected = '';         // 지금 보고 있는 기기 키
  var gridMode = false;      // 한눈에 보기
  var gridSignature = '';    // 그리드 타일을 다시 만들 필요가 있는지 비교용
  var viewerPaused = false;  // 뷰어가 '촬영 중지'(실시간 보기 정지)를 눌렀는지

  try { selected = localStorage.getItem('cctv-device') || ''; } catch (e) { selected = ''; }

  function deviceByKey(key) {
    for (var i = 0; i < devices.length; i++) {
      if (devices[i].device === key) return devices[i];
    }
    return null;
  }

  function deviceLabel(d) {
    if (!d) return '';
    return d.device_name || d.device || '';
  }

  function streamUrlFor(key) {
    return '/api/cctv/stream' + (key ? ('?device=' + encodeURIComponent(key) + '&t=') : '?t=') + Date.now();
  }

  var tabsSignature = '';

  function renderTabs() {
    var box = $('devTabs');
    if (!box) return;
    var signature = devices.map(function (d) {
      return [d.device, d.online ? 1 : 0, deviceLabel(d), d.fps || 0].join(':');
    }).join('|') + '#' + selected + '#' + (gridMode ? 1 : 0);
    var gridBtn = $('btnGrid');
    if (signature === tabsSignature && box.childNodes.length) {
      if (gridBtn) {
        gridBtn.style.display = devices.length > 1 ? '' : 'none';
        gridBtn.className = 'chip' + (gridMode ? ' on' : '');
        gridBtn.textContent = gridMode ? '▣ 한 대만 보기' : '▦ 한눈에 보기';
      }
      return;
    }
    tabsSignature = signature;
    var html = '';
    for (var i = 0; i < devices.length; i++) {
      var d = devices[i];
      var on = (d.device === selected && !gridMode) ? ' on' : '';
      html += '<button type="button" class="tab' + on + '" data-device="' + esc(d.device) + '">'
        + '<span class="dot ' + (d.online ? 'on' : 'off') + '"></span>'
        + '📷 ' + esc(deviceLabel(d))
        + (d.fps ? ' · ' + esc(d.fps) + 'fps' : '')
        + '</button>';
    }
    box.innerHTML = html;
    var tabs = box.querySelectorAll('.tab');
    for (var k = 0; k < tabs.length; k++) {
      (function (btn) {
        btn.addEventListener('click', function () {
          var key = btn.getAttribute('data-device');
          if (!key) return;
          setGrid(false);
          selectDevice(key);
        });
      })(tabs[k]);
    }
    if (gridBtn) {
      gridBtn.style.display = devices.length > 1 ? '' : 'none';
      gridBtn.className = 'chip' + (gridMode ? ' on' : '');
      gridBtn.textContent = gridMode ? '▣ 한 대만 보기' : '▦ 한눈에 보기';
    }
  }

  function selectDevice(key) {
    if (!key || key === selected) { renderTabs(); return; }
    selected = key;
    saveSelected(key);
    rot = rotationFor(key);
    // 기기를 바꾸면 다른 폰의 녹화 화면은 닫는다.
    if (typeof stopRecPlayback === 'function') stopRecPlayback(true);
    updateRotateLabel();
    renderTabs();
    layoutVideo();
    connectStream(true);
    refresh();
  }

  // ---- 영상 회전: 기기별로 0° → 90° → 180° → 270° (localStorage) ----------
  // 예전에는 기기 구분 없이 'cctv-rotation' 하나를 썼다. 첫 기기만 그 값을 물려받고
  // 나머지 기기는 0° 부터 시작하도록 한 번만 옮긴다.
  var legacyRot = null;
  try {
    var legacyValue = parseInt(localStorage.getItem('cctv-rotation'), 10);
    if (!isNaN(legacyValue) && legacyValue % 90 === 0) legacyRot = ((legacyValue % 360) + 360) % 360;
  } catch (e) { legacyRot = null; }

  function rotationFor(key) {
    try {
      var raw = localStorage.getItem('cctv-rotation:' + (key || ''));
      if (raw !== null) {
        var saved = parseInt(raw, 10);
        if (!isNaN(saved) && saved % 90 === 0) return ((saved % 360) + 360) % 360;
      }
    } catch (e) {}
    if (legacyRot !== null) {
      var value = legacyRot;
      legacyRot = null;
      try {
        localStorage.removeItem('cctv-rotation');
        localStorage.setItem('cctv-rotation:' + (key || ''), String(value));
      } catch (e) {}
      return value;
    }
    return 0;
  }

  var rot = rotationFor(selected);

  function updateRotateLabel() {
    var btn = $('btnRotate');
    if (btn) btn.textContent = '🔄 ' + rot + '°';
  }

  function setRotation(deg) {
    rot = ((deg % 360) + 360) % 360;
    try {
      localStorage.setItem('cctv-rotation:' + (selected || ''), String(rot));
    } catch (e) {}
    updateRotateLabel();
    layoutVideo();
    applyGridRotation();
  }

  // ---- 스트림 자동 재연결 --------------------------------------------------
  // 모바일 브라우저는 화면을 벗어나면 MJPEG 연결을 끊어 버린다. 돌아왔을 때
  // 멈춘 화면이 남지 않도록 다시 붙이고, 안 보이는 동안에는 연결을 닫아
  // 데이터·배터리를 아낀다.
  var RECONNECT_COOLDOWN_MS = 1500;   // 너무 자주 새로 붙지 않게
  var STALL_LIMIT_MS = 12000;         // 카메라는 켜졌는데 화면이 이만큼 안 바뀌면 다시 연결
  var lastConnectAt = 0;
  var lastFrameSeq = -1;
  var lastFrameSeqAt = 0;
  var streamPaused = false;
  var wasHidden = false;

  function connectStream(force) {
    if (streamPaused || gridMode || viewerPaused) return;
    var now = Date.now();
    if (!force && now - lastConnectAt < RECONNECT_COOLDOWN_MS) return;
    lastConnectAt = now;
    lastFrameSeqAt = now;
    streamImg.src = streamUrlFor(selected);
  }

  function pauseStream() {
    streamPaused = true;
    try { streamImg.removeAttribute('src'); } catch (e) {}
  }

  function resumeStream() {
    streamPaused = false;
    connectStream(true);
    refresh();
  }

  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'hidden') {
      wasHidden = true;
      pauseStream();
      stopGridStreams();
    } else if (wasHidden || streamPaused) {
      wasHidden = false;
      resumeStream();
      if (gridMode) startGridStreams();
    }
  });

  window.addEventListener('focus', function () {
    if (document.visibilityState !== 'hidden' && (wasHidden || streamPaused)) {
      wasHidden = false;
      resumeStream();
      if (gridMode) startGridStreams();
    }
  });

  // 뒤로 가기로 되살아난 페이지(bfcache)에서는 끊긴 스트림이 그대로 남는다.
  window.addEventListener('pageshow', function (event) {
    if (document.visibilityState === 'hidden') return;
    if (event && event.persisted) {
      streamPaused = false;
      connectStream(true);
    } else {
      connectStream(false);
    }
  });

  // ---- 영상 크기·회전 배치 -------------------------------------------------
  var ratioCache = 0;

  function videoRatio() {
    var w = streamImg.naturalWidth || 0, h = streamImg.naturalHeight || 0;
    if (w > 0 && h > 0) return w / h;
    return 4 / 3;   // 기본 화질(mid) 촬영 비율
  }

  function isFullscreen() { return document.body.className.indexOf('fullscreen') >= 0; }

  // 화면 배치가 바뀌어도(전체 화면·한눈에 보기) 스트림이 다시 붙도록 */
  function layoutVideo() {
    var stage = $('stage');
    if (!stage) return;
    var full = isFullscreen();
    var cw = stage.clientWidth || Math.max(240, window.innerWidth - 24);
    var maxH = full
      ? (stage.clientHeight || window.innerHeight)
      : Math.max(200, Math.min(Math.round(window.innerHeight * 0.62), 680));
    var r = videoRatio();
    var hImg, wImg, boxH;
    if (rot % 180 === 0) {
      hImg = Math.min(cw / r, maxH);
      wImg = hImg * r;
      boxH = hImg;
    } else {
      // 90°/270°: 회전한 상자의 폭이 영상 높이, 높이가 영상 폭이 된다
      hImg = Math.min(cw, maxH / r) - 1;
      wImg = hImg * r;
      boxH = wImg;
    }
    hImg = Math.max(60, Math.floor(hImg));
    wImg = Math.max(60, Math.floor(wImg));
    boxH = Math.max(60, Math.floor(boxH));
    if (full) {
      stage.style.height = '';
    } else {
      stage.style.height = boxH + 'px';
    }
    streamImg.style.width = wImg + 'px';
    streamImg.style.height = hImg + 'px';
    streamImg.style.transform = 'rotate(' + rot + 'deg)';
  }

  var resizeTimer = null;
  window.addEventListener('resize', function () {
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = setTimeout(layoutVideo, 120);
  });

  $('btnRotate').addEventListener('click', function () {
    setRotation(rot + 90);
  });

  streamImg.addEventListener('load', function () {
    lastFrameSeqAt = Date.now();
    var r = videoRatio();
    if (!ratioCache || Math.abs(r - ratioCache) / ratioCache > 0.02) {
      ratioCache = r;
      layoutVideo();
    }
  });
  streamImg.addEventListener('error', function () {
    if (streamPaused || gridMode || viewerPaused) return;
    setTimeout(function () { connectStream(true); }, 1200);
  });

  // ---- 한눈에 보기(그리드) -------------------------------------------------
  function setGrid(on) {
    if (gridMode === on) { renderTabs(); return; }
    gridMode = on;
    setBodyClass('grid', on);
    $('grid').className = 'gridview' + (on ? ' show' : '');
    renderTabs();
    if (on) {
      pauseStream();
      renderGrid(true);
      startGridStreams();
    } else {
      stopGridStreams();
      renderGrid(false);
      streamPaused = false;
      if (!selected) {
        var first = devices[0];
        selected = first ? first.device : '';
        saveSelected(selected);
      }
      connectStream(true);
      layoutVideo();
    }
  }

  function renderGrid(force) {
    if (!gridMode && !force) return;
    var signature = devices.map(function (d) { return d.device; }).join('|');
    if (!force && signature === gridSignature) {
      // 기기 구성이 그대로면 라벨·온라인 표시만 새로 칠한다.
      var tiles = $('grid').querySelectorAll('.tile');
      for (var t = 0; t < tiles.length; t++) {
        var key = tiles[t].getAttribute('data-device');
        var d = deviceByKey(key);
        var label = tiles[t].querySelector('.tlabel');
        if (label) label.textContent = (d && d.online ? '● ' : '○ ') + deviceLabel(d || { device: key });
      }
      return;
    }
    gridSignature = signature;
    var box = $('grid');
    box.innerHTML = '';
    if (!devices.length) {
      var empty = document.createElement('div');
      empty.className = 'card';
      empty.style.padding = '14px';
      empty.style.fontSize = '12.5px';
      empty.textContent = '등록된 기기가 없습니다. 폰에서 초경량 CCTV 앱을 켜고 [▶ 촬영 시작]을 누르면 여기에 나타납니다.';
      box.appendChild(empty);
      return;
    }
    for (var i = 0; i < devices.length; i++) {
      (function (d) {
        var tile = document.createElement('div');
        tile.className = 'tile';
        tile.setAttribute('data-device', d.device);
        var img = document.createElement('img');
        img.className = 'gimg';
        img.alt = deviceLabel(d);
        img.addEventListener('click', function () {
          setGrid(false);
          selectDevice(d.device);
        });
        img.addEventListener('error', function () {
          if (!gridMode) return;
          setTimeout(function () { if (gridMode) img.src = streamUrlFor(d.device); }, 1500);
        });
        var label = document.createElement('div');
        label.className = 'tlabel';
        label.textContent = (d.online ? '● ' : '○ ') + deviceLabel(d);
        tile.appendChild(img);
        tile.appendChild(label);
        box.appendChild(tile);
      })(devices[i]);
    }
    applyGridRotation();
  }

  function applyGridRotation() {
    var tiles = $('grid').querySelectorAll('.tile');
    for (var i = 0; i < tiles.length; i++) {
      var key = tiles[i].getAttribute('data-device');
      var img = tiles[i].querySelector('img');
      if (!img) continue;
      var deg = rotationFor(key);
      img.style.transform = deg ? ('rotate(' + deg + 'deg)') : '';
    }
  }

  function startGridStreams() {
    var imgs = $('grid').querySelectorAll('img');
    for (var i = 0; i < imgs.length; i++) {
      imgs[i].src = streamUrlFor(imgs[i].parentNode.getAttribute('data-device'));
    }
  }

  function stopGridStreams() {
    var imgs = $('grid').querySelectorAll('img');
    for (var i = 0; i < imgs.length; i++) {
      try { imgs[i].removeAttribute('src'); } catch (e) {}
    }
  }

  $('btnGrid').addEventListener('click', function () { setGrid(!gridMode); });
  $('btnReload').addEventListener('click', function () {
    if (gridMode) { stopGridStreams(); startGridStreams(); }
    else connectStream(true);
    refresh();
  });

  // ---- 명령 ---------------------------------------------------------------
  function command(name, extra, onOk, onErr) {
    var body = { command: name, device: selected };
    if (extra) {
      for (var k in extra) {
        if (Object.prototype.hasOwnProperty.call(extra, k)) body[k] = extra[k];
      }
    }
    postJson('/api/cctv/command', body, onOk, onErr || function (e) { alert(e); });
  }

  function fmtAgo(sec) {
    if (sec === null || sec === undefined) return '-';
    if (sec < 3) return '방금';
    if (sec < 60) return sec + '초 전';
    if (sec < 3600) return Math.floor(sec / 60) + '분 전';
    return Math.floor(sec / 3600) + '시간 전';
  }

  function refreshDevices(cb) {
    getJson('/api/cctv/devices', function (j) {
      clearProblem();
      devices = (j && j.devices) || [];
      var found = deviceByKey(selected);
      if (!found) {
        var online = null;
        for (var i = 0; i < devices.length; i++) {
          if (devices[i].online) { online = devices[i]; break; }
        }
        var pick = online || devices[0];
        selected = pick ? pick.device : '';
        saveSelected(selected);
        rot = rotationFor(selected);
        updateRotateLabel();
      }
      renderTabs();
      if (gridMode) renderGrid(false);
      if (cb) cb();
    }, showProblem);
  }

  var flashOn = false;

  /** 배터리 옆 문구 — 충전중(2)/충전완료(5)를 방전과 구분해 보여 준다(v1.0.8). */
  function batteryHint(charging, status) {
    if (status === 5) return ' ⚡충전완료';
    if (status === 2) return ' ⚡충전중';
    if (charging) return ' ⚡충전중';
    return '';
  }

  function setIndicator(id, on) {
    var el = $(id);
    if (el) el.className = 'd' + (on ? ' on' : '');
  }

  function setShootUi(paused) {
    var btn = $('btnShoot');
    if (btn) {
      btn.className = 'shoot' + (paused ? ' paused' : '');
      btn.textContent = paused ? '▶ 촬영 시작' : '⏹ 촬영 중지';
    }
    var note = $('shootNote');
    if (note) {
      note.textContent = paused
        ? '지금 폰은 영상을 보내지 않습니다(폰 녹화는 계속). [▶ 촬영 시작]을 누르면 다시 보입니다.'
        : '폰이 이 화면으로 영상을 보내고 있습니다. 중지하면 데이터·배터리를 아낍니다(폰 녹화는 계속).';
    }
  }

  function applyStatus(s) {
    s = s || {};
    var online = !!s.camera_online;
    var rec = !!s.recording;
    var paused = !!s.viewer_paused;
    var fpsValue = (s.fps === null || s.fps === undefined) ? null : s.fps;

    $('dot').className = 'dot' + (serverOk ? (online ? ' on' : ' off') : ' err');
    $('shootState').textContent = rec ? '촬영' : '대기';
    $('conn').textContent = online ? '연결됨' : '오프라인';
    $('fpsState').textContent = fpsValue === null ? '-' : (fpsValue + 'fps');
    $('fpsNow').textContent = fpsValue === null ? '-' : (fpsValue + ' fps');
    $('battery').textContent = (s.battery === null || s.battery === undefined)
      ? '-' : (s.battery + '%' + batteryHint(s.charging, s.charging_status));

    setIndicator('indShoot', rec);
    setIndicator('indPrev', online && !!s.streaming_wanted);
    setIndicator('indFlash', !!s.flash);

    $('lastframe').textContent = fmtAgo(s.last_frame_sec_ago);
    $('devname').textContent = s.device_name || '-';
    $('quality').textContent = qualityText[s.quality] || s.quality || '-';
    $('camstat').textContent = s.camera === 'front' ? '전면' : (s.camera === 'back' ? '후면' : '-');
    $('flash').textContent = s.flash ? '켜짐' : '꺼짐';
    flashOn = !!s.flash;
    $('screen').textContent = s.screen_on === false ? '꺼짐' : (s.screen_on ? '켜짐' : '-');
    $('appv').textContent = s.app_version || '-';
    $('tokenHint').textContent = s.camera_token_hint || '-';
    $('streamState').textContent = paused
      ? '실시간 보기 정지'
      : (s.streaming_wanted ? '실시간 전송 중' : '대기(전송 안 함)');

    $('btnQLow').className = 'btn' + (s.quality === 'low' ? ' on' : '');
    $('btnQMid').className = 'btn' + (s.quality === 'mid' ? ' on' : '');
    $('btnQHigh').className = 'btn' + (s.quality === 'high' ? ' on' : '');

    var front = s.camera === 'front';
    $('btnCamera').textContent = front ? '🤳 전면' : '📷 후면';
    $('btnCamera').className = 'btn ' + (front ? 'front' : 'back');
    // 전면 카메라에는 플래시가 없다 — 버튼을 잠근다(불필요한 명령을 막는다).
    $('btnFlash').disabled = front;
    if (front) {
      $('btnFlash').textContent = '🔦 플래시(후면 전용)';
      $('btnFlash').className = 'btn';
    } else {
      $('btnFlash').textContent = s.flash ? '💡 플래시 켜짐' : '🔦 플래시 끔';
      $('btnFlash').className = 'btn' + (s.flash ? ' flashon' : '');
    }

    var fpsButtons = $('fpsRow').querySelectorAll('button');
    for (var i = 0; i < fpsButtons.length; i++) {
      var value = parseInt(fpsButtons[i].getAttribute('data-fps'), 10);
      fpsButtons[i].className = (fpsValue !== null && value === fpsValue) ? 'on' : '';
    }

    if (viewerPaused !== paused) {
      viewerPaused = paused;
      if (paused) pauseStream(); else resumeStream();
    }
    setShootUi(paused);

    if (paused) {
      hint.style.display = 'flex';
      $('hintTitle').textContent = '일시 정지했습니다';
      $('hintBody').textContent = '폰은 녹화를 계속합니다. [▶ 촬영 시작]을 누르면 실시간 화면이 다시 나옵니다.';
      return;
    }

    var fresh = s.last_frame_sec_ago !== null && s.last_frame_sec_ago !== undefined && s.last_frame_sec_ago <= 8;
    // 상태는 도는데 이 화면의 프레임만 안 바뀌면 스트림을 다시 붙인다.
    var seq = (s.frame_seq === undefined || s.frame_seq === null) ? -1 : s.frame_seq;
    var nowMs = Date.now();
    if (seq !== lastFrameSeq) {
      lastFrameSeq = seq;
      lastFrameSeqAt = nowMs;
    } else if (s.camera_online && !streamPaused && !gridMode && lastFrameSeqAt && nowMs - lastFrameSeqAt > STALL_LIMIT_MS) {
      connectStream(false);
    }
    if (fresh) {
      hint.style.display = 'none';
    } else {
      hint.style.display = 'flex';
      if (online) {
        $('hintTitle').textContent = '영상을 기다리는 중…';
        $('hintBody').textContent = '카메라는 연결돼 있는데 아직 새 영상이 없습니다. 잠시만 기다려 주세요.';
      } else {
        $('hintTitle').textContent = '카메라가 꺼져 있습니다';
        $('hintBody').textContent = '폰에서 초경량 CCTV 앱을 켜고 [▶ 촬영 시작]을 누르면 영상이 나타납니다.';
      }
    }
  }

  function refresh() {
    var url = '/api/cctv/status' + (selected ? ('?device=' + encodeURIComponent(selected)) : '');
    getJson(url, function (s) {
      clearProblem();
      if (!selected && s && s.device) {
        selected = s.device;
        saveSelected(selected);
        rot = rotationFor(selected);
        updateRotateLabel();
        renderTabs();
        connectStream(true);
      }
      applyStatus(s);
    }, showProblem);
  }

  // 화질 버튼(낮음·중간·높음)
  var cmdButtons = document.querySelectorAll('[data-cmd]');
  for (var c = 0; c < cmdButtons.length; c++) {
    (function (btn) {
      btn.addEventListener('click', function () {
        command(btn.getAttribute('data-cmd'), null, function () { setTimeout(refresh, 600); });
      });
    })(cmdButtons[c]);
  }

  // 초당 프레임: 숫자 버튼 + ◀ ▶ 스테퍼
  function setFps(fps) {
    command('fps', { fps: fps }, function () {
      $('fpsNow').textContent = fps + ' fps';
      setTimeout(refresh, 700);
    });
  }

  var fpsButtons = $('fpsRow').querySelectorAll('button');
  for (var f = 0; f < fpsButtons.length; f++) {
    (function (btn) {
      btn.addEventListener('click', function () {
        setFps(parseInt(btn.getAttribute('data-fps'), 10));
      });
    })(fpsButtons[f]);
  }

  function stepFps(delta) {
    var current = parseInt($('fpsNow').textContent, 10);
    var index = 1;
    for (var i = 0; i < FPS_LIST.length; i++) {
      if (FPS_LIST[i] === current) { index = i; break; }
    }
    index = Math.max(0, Math.min(FPS_LIST.length - 1, index + delta));
    setFps(FPS_LIST[index]);
  }

  $('fpsPrev').addEventListener('click', function () { stepFps(-1); });
  $('fpsNext').addEventListener('click', function () { stepFps(1); });

  // ---- 촬영 시작/중지 (뷰어의 실시간 보기) ---------------------------------
  $('btnShoot').addEventListener('click', function () {
    var next = !viewerPaused;
    command(next ? 'stream_off' : 'stream_on', null, function () {
      viewerPaused = next;
      setShootUi(next);
      if (next) pauseStream(); else resumeStream();
      setTimeout(refresh, 500);
    });
  });

  // 카메라도 한 버튼 토글로: 지금 상태의 반대(전면 ↔ 후면)를 보낸다.
  $('btnCamera').addEventListener('click', function () {
    var next = ($('camstat').textContent === '전면') ? 'back' : 'front';
    command(next, null, function () { setTimeout(refresh, 500); });
  });

  // 플래시 켜기/끄기는 한 버튼으로: 지금 상태의 반대를 보낸다.
  $('btnFlash').addEventListener('click', function () {
    if ($('camstat').textContent === '전면') return;   // 전면 카메라에서는 플래시를 쓰지 않는다
    var next = !flashOn;
    flashOn = next;
    $('btnFlash').textContent = next ? '💡 플래시 켜짐' : '🔦 플래시 끔';
    $('btnFlash').className = 'btn' + (next ? ' flashon' : '');
    command(next ? 'flash_on' : 'flash_off', null, function () { setTimeout(refresh, 600); }, function (e) {
      alert(e);
      refresh();
    });
  });

  // ---- 스냅샷: 지금 고른 각도대로 돌려 JPEG 로 내려받는다 -----------------
  function rotateBlob(blob, deg, onOk, onErr) {
    if (!deg || deg % 360 === 0) { onOk(URL.createObjectURL(blob)); return; }
    var src = URL.createObjectURL(blob);
    var img = new Image();
    img.onload = function () {
      try {
        var w = img.naturalWidth || img.width;
        var h = img.naturalHeight || img.height;
        var swap = deg % 180 !== 0;
        var canvas = document.createElement('canvas');
        canvas.width = swap ? h : w;
        canvas.height = swap ? w : h;
        var ctx = canvas.getContext('2d');
        ctx.translate(canvas.width / 2, canvas.height / 2);
        ctx.rotate(deg * Math.PI / 180);
        ctx.drawImage(img, -w / 2, -h / 2, w, h);
        var finish = function (href) {
          try { URL.revokeObjectURL(src); } catch (e) {}
          onOk(href);
        };
        if (canvas.toBlob) {
          canvas.toBlob(function (out) {
            if (out) finish(URL.createObjectURL(out));
            else onErr('이미지를 만들지 못했습니다.');
          }, 'image/jpeg', 0.92);
        } else {
          finish(canvas.toDataURL('image/jpeg', 0.92));
        }
      } catch (e) {
        try { URL.revokeObjectURL(src); } catch (e2) {}
        onErr('이미지를 만들지 못했습니다.');
      }
    };
    img.onerror = function () {
      try { URL.revokeObjectURL(src); } catch (e) {}
      onErr('영상을 읽지 못했습니다.');
    };
    img.src = src;
  }

  $('btnSnap').addEventListener('click', function () {
    var url = '/api/cctv/frame' + (selected ? ('?device=' + encodeURIComponent(selected)) : '');
    var xhr = new XMLHttpRequest();
    xhr.open('GET', url + (url.indexOf('?') >= 0 ? '&' : '?') + '_=' + Date.now(), true);
    try { xhr.responseType = 'blob'; } catch (e) {}
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) return;
      if (xhr.status === 401) { location.href = '/cctv'; return; }
      if (xhr.status !== 200 || !xhr.response) {
        alert(xhr.status === 404 ? '아직 저장할 영상이 없습니다.' : ('스냅샷을 받지 못했습니다. (HTTP ' + xhr.status + ')'));
        return;
      }
      rotateBlob(xhr.response, rot, function (href) {
        var d = new Date();
        var p = function (n) { return (n < 10 ? '0' : '') + n; };
        var name = 'cctv-' + (selected ? selected + '-' : '') + d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate())
          + '-' + p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds()) + '.jpg';
        var a = document.createElement('a');
        a.href = href;
        a.download = name;
        document.body.appendChild(a);
        a.click();
        setTimeout(function () { try { URL.revokeObjectURL(href); } catch (e) {} a.remove(); }, 1500);
      }, function (msg) { alert(msg); });
    };
    xhr.onerror = function () { alert('서버에 연결하지 못했습니다.'); };
    xhr.send();
  });

  function toggleFull() {
    setBodyClass('fullscreen', !isFullscreen());
    $('btnFull').textContent = isFullscreen() ? '✕ 닫기' : '⛶ 전체';
    // 전체 화면으로 바뀐 뒤 화면 크기에 맞춰 다시 배치한다.
    raf(function () { layoutVideo(); });
    setTimeout(layoutVideo, 60);
  }

  $('btnFull').addEventListener('click', function () {
    toggleFull();
  });

  $('stage').addEventListener('click', function () {
    if (isFullscreen()) toggleFull();
  });

  // ---- 서버·보안 설정 ------------------------------------------------------
  function setMsg(text, isErr) {
    var m = $('setMsg');
    if (!m) return;
    m.textContent = text;
    m.className = 'msg' + (isErr ? ' err' : '');
  }

  $('btnSavePw').addEventListener('click', function () {
    var a = $('newpw').value, b = $('newpw2').value;
    if (a.length < 6) { setMsg('비밀번호는 6자 이상이어야 합니다.', true); return; }
    if (a !== b) { setMsg('두 비밀번호가 다릅니다.', true); return; }
    postJson('/api/cctv/settings', { new_password: a }, function () {
      setMsg('비밀번호를 바꿨습니다. 다음 로그인부터 새 비밀번호를 쓰세요.');
      $('newpw').value = '';
      $('newpw2').value = '';
    }, function (e) { setMsg(e, true); });
  });

  $('btnNewToken').addEventListener('click', function () {
    if (!confirm('카메라 토큰을 새로 만들까요? 폰 앱에도 새 토큰을 넣어야 영상이 올라옵니다.')) return;
    postJson('/api/cctv/settings', { regenerate_camera_token: true }, function (j) {
      setMsg('새 카메라 토큰: ' + j.camera_token + '  (폰 앱에 입력하세요)');
      refresh();
    }, function (e) { setMsg(e, true); });
  });

  // ---- 폰에 저장된 녹화 보기(사진 + 소리 싱크 재생) ------------------------
  // 폰 저장소가 원본이다. 구간을 고르면 서버가 폰에 요청하고, 폰이 zip 으로 올린 뒤
  // 서버가 풀어 둔 프레임·소리를 브라우저에서 맞춰 재생한다.
  var rec = {
    seg: '', playing: false, frames: [], duration: 0, startedAt: 0, audio: false,
    timer: 0, pollTimer: 0, idx: -1, pos: 0, lastTick: 0
  };

  function recUrl(path) {
    var q = '?device=' + encodeURIComponent(selected);
    if (rec.seg) q += '&segment=' + encodeURIComponent(rec.seg);
    return path + q;
  }

  function fmtBytes(bytes) {
    var n = Number(bytes || 0);
    if (n >= 1073741824) return (n / 1073741824).toFixed(2) + 'GB';
    if (n >= 1048576) return (n / 1048576).toFixed(1) + 'MB';
    if (n >= 1024) return Math.round(n / 1024) + 'KB';
    return n + 'B';
  }

  function fmtClock(ms) {
    var total = Math.max(0, Math.floor(Number(ms || 0) / 1000));
    var m = Math.floor(total / 60);
    return m + ':' + ('0' + (total % 60)).slice(-2);
  }

  // 구간 시각은 앱과 같은 'YYYY-MM-DD HH:MM:SS' 로 보여 준다(v1.0.10).
  function fmtWhen(ms) {
    if (!ms) return '-';
    var d = new Date(Number(ms));
    var p = function (n) { return (n < 10 ? '0' : '') + n; };
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
      + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  function loadRecList() {
    var box = $('recList');
    if (!box) return;
    getJson('/api/cctv/recordings?device=' + encodeURIComponent(selected), function (j) {
      var items = (j && j.recordings) || [];
      if (!j || !j.device) {
        $('recInfo').textContent = '기기가 없습니다.';
      } else if (!items.length) {
        $('recInfo').textContent = (j.recording ? '저장 중 · ' : '') + '아직 폰에 저장된 녹화가 없습니다.';
      } else {
        $('recInfo').textContent = '구간 ' + items.length + '개 · ' + fmtBytes(j.total_bytes)
          + (j.capacity_bytes ? (' / ' + fmtBytes(j.capacity_bytes)) : '')
          + (j.recording ? ' · 저장 중' : '');
      }
      box.innerHTML = '';
      // 최근 구간이 위로 오게(폰 목록은 오래된 것 → 최근 것)
      items.slice().reverse().forEach(function (item) {
        var wrap = document.createElement('div');
        wrap.className = 'recitem' + (item.id === rec.seg ? ' on' : '');
        wrap.setAttribute('data-seg', item.id);
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'recopen';
        var title = document.createElement('div');
        title.className = 'rt';
        title.textContent = fmtWhen(item.started_at) + ' · ' + fmtClock(item.duration_ms);
        var meta = document.createElement('div');
        meta.className = 'rm';
        meta.textContent = '사진 ' + (item.frames || 0) + '장 · ' + fmtBytes(item.bytes)
          + (item.has_audio ? ' · 🔈 소리' : ' · 소리 없음')
          + (item.cached ? ' · ⬇ 준비됨' : '');
        btn.appendChild(title);
        btn.appendChild(meta);
        btn.addEventListener('click', function () { openRecording(item); });
        wrap.appendChild(btn);

        // 구간별 내려받기(zip) · 지우기(폰에서 삭제)
        var acts = document.createElement('div');
        acts.className = 'recacts';
        var dl = document.createElement('button');
        dl.type = 'button';
        dl.className = 'dl';
        dl.textContent = '⬇ 내려받기';
        dl.title = '이 구간을 zip 으로 내려받습니다';
        dl.addEventListener('click', function (e) {
          e.stopPropagation();
          downloadRecording(item);
        });
        var del = document.createElement('button');
        del.type = 'button';
        del.className = 'del';
        del.textContent = '🗑 지우기';
        del.title = '폰 저장소에서 이 구간을 지웁니다';
        del.addEventListener('click', function (e) {
          e.stopPropagation();
          deleteRecording(item);
        });
        acts.appendChild(dl);
        acts.appendChild(del);
        wrap.appendChild(acts);
        box.appendChild(wrap);
      });
    }, function () {
      $('recInfo').textContent = '목록을 받지 못했습니다.';
    });
  }

  function setRecMsg(text, isErr) {
    var box = $('recMsg');
    if (!box) return;
    box.textContent = text || '';
    box.className = 'msg' + (isErr ? ' err' : '');
  }

  function stopRecPlayback(clearSource) {
    rec.playing = false;
    if (rec.timer) { caf(rec.timer); rec.timer = 0; }
    if (rec.pollTimer) { clearTimeout(rec.pollTimer); rec.pollTimer = 0; }
    var audio = $('recAudio');
    if (audio) {
      try { audio.pause(); } catch (e) {}
      if (clearSource) { try { audio.removeAttribute('src'); audio.load(); } catch (e) {} }
    }
    if ($('btnRecPlay')) $('btnRecPlay').textContent = '▶ 재생';
  }

  function openRecording(item) {
    stopRecPlayback(true);
    rec.seg = item.id;
    rec.startedAt = item.started_at || 0;
    rec.frames = [];
    rec.idx = -1;
    rec.pos = 0;
    rec.duration = Math.max(1000, Number(item.duration_ms || 0));
    $('recPlayer').style.display = '';
    $('recAudio').style.display = 'none';
    $('recFrame').removeAttribute('src');
    setRecMsg('폰에 이 구간을 요청했습니다. 잠시만 기다려 주세요…');
    var items = $('recList').querySelectorAll('.recitem');
    for (var i = 0; i < items.length; i++) {
      items[i].className = 'recitem' + (items[i].getAttribute('data-seg') === rec.seg ? ' on' : '');
    }
    postJson('/api/cctv/recordings/request', { segment: rec.seg, device: selected }, function (j) {
      if (j.state === 'ready') { checkRecStatus(false); return; }
      checkRecStatus(true);
    }, function (e) { setRecMsg(e, true); });
  }

  function checkRecStatus(isPoll) {
    if (!rec.seg) return;
    if (rec.pollTimer) { clearTimeout(rec.pollTimer); rec.pollTimer = 0; }
    getJson(recUrl('/api/cctv/recordings/status'), function (s) {
      if (s.state === 'ready') {
        rec.frames = s.frames || [];
        rec.audio = !!s.audio;
        if (s.duration_ms) rec.duration = Math.max(1000, Number(s.duration_ms));
        if (s.started_at) rec.startedAt = s.started_at;
        setupRecPlayer();
        return;
      }
      var waited = Number(s.waited_sec || 0);
      if (s.state === 'queued') {
        setRecMsg('요청을 보냈습니다. 폰이 준비하는 중… (' + waited + '초)');
      } else if (s.state === 'uploading') {
        setRecMsg('폰이 녹화를 보내는 중… (' + waited + '초)');
      } else if (s.state === 'missing') {
        setRecMsg('그 구간이 폰에 없습니다. 목록을 새로 고쳐 주세요.', true);
        return;
      } else {
        setRecMsg(s.error || (isPoll ? '아직 준비되지 않았습니다.' : '구간을 다시 선택해 주세요.'));
      }
      if (waited > 90) {
        setRecMsg('폰이 시간 안에 보내지 못했습니다. 잠시 뒤 다시 눌러 주세요.', true);
        return;
      }
      rec.pollTimer = setTimeout(function () { checkRecStatus(true); }, 2000);
    }, function () {
      rec.pollTimer = setTimeout(function () { checkRecStatus(true); }, 3000);
    });
  }

  // ---- 구간 내려받기(zip) · 지우기(폰에서 삭제) ---------------------------
  function recDownloadUrl(seg) {
    return '/api/cctv/recordings/download?device=' + encodeURIComponent(selected)
      + '&segment=' + encodeURIComponent(seg);
  }

  function startRecDownload(seg) {
    var a = document.createElement('a');
    a.href = recDownloadUrl(seg);
    a.download = 'cctv-' + seg + '.zip';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setRecMsg('내려받기를 시작했습니다 — 브라우저의 내려받기 폴더를 보세요.');
  }

  function waitThenDownload(seg, tries) {
    if (tries > 90) {
      setRecMsg('폰이 시간 안에 보내지 못했습니다. 잠시 뒤 다시 눌러 주세요.', true);
      return;
    }
    var url = '/api/cctv/recordings/status?device=' + encodeURIComponent(selected)
      + '&segment=' + encodeURIComponent(seg);
    getJson(url, function (s) {
      if (s.state === 'ready') { startRecDownload(seg); return; }
      if (s.state === 'missing') { setRecMsg('그 구간이 폰에 없습니다. 목록을 새로 고쳐 주세요.', true); return; }
      setRecMsg('폰이 이 구간을 보내는 중입니다… (' + Number(s.waited_sec || 0) + '초)');
      setTimeout(function () { waitThenDownload(seg, tries + 1); }, 2000);
    }, function () {
      setTimeout(function () { waitThenDownload(seg, tries + 1); }, 3000);
    });
  }

  function downloadRecording(item) {
    if (item.cached) { startRecDownload(item.id); return; }
    // 아직 폰에서 올라오지 않았으면 먼저 요청하고, 준비되면 내려받는다.
    setRecMsg('폰에 이 구간을 요청했습니다. 준비되면 자동으로 내려받습니다…');
    postJson('/api/cctv/recordings/request', { segment: item.id, device: selected }, function () {
      waitThenDownload(item.id, 0);
    }, function (e) { setRecMsg(e, true); });
  }

  function deleteRecording(item) {
    var when = fmtWhen(item.started_at) + ' · ' + fmtClock(item.duration_ms);
    var ask = '폰 저장소에서 이 녹화 구간을 지울까요? ' + when
      + ' · 사진 ' + (item.frames || 0) + '장 · ' + fmtBytes(item.bytes)
      + ' — 지운 영상은 되돌릴 수 없습니다.';
    if (!window.confirm(ask)) return;
    setRecMsg('삭제 요청을 보내는 중…');
    postJson('/api/cctv/recordings/delete', { segments: [item.id], device: selected }, function () {
      if (rec.seg === item.id) {
        rec.seg = '';
        stopRecPlayback(true);
        $('recPlayer').style.display = 'none';
      }
      setRecMsg('폰에 삭제 요청을 보냈습니다 — 다음 연결(≤4초)에 폰에서 지워지고 목록이 갱신됩니다.');
      loadRecList();
    }, function (e) { setRecMsg(e, true); });
  }

  function setupRecPlayer() {
    var audio = $('recAudio');
    if (rec.audio) {
      audio.style.display = '';
      audio.src = recUrl('/api/cctv/recordings/audio') + '&v=' + (rec.startedAt || 0);
      setRecMsg('소리와 사진을 맞춰 재생합니다. ▶ 재생을 누르세요.');
    } else {
      audio.style.display = 'none';
      setRecMsg(rec.frames.length
        ? ('사진 ' + rec.frames.length + '장 (소리 없음) · ▶ 를 누르면 사진으로 재생합니다.')
        : '이 구간에 사진이 없습니다.');
    }
    rec.pos = 0;
    rec.idx = -1;
    $('recSeek').max = String(rec.duration);
    $('recSeek').value = '0';
    $('recTime').textContent = '0:00 / ' + fmtClock(rec.duration);
    showRecFrameAt(0);
  }

  function recFrameUrl(offset) {
    return recUrl('/api/cctv/recordings/frame') + '&offset=' + offset + '&v=' + (rec.startedAt || 0);
  }

  function showRecFrameAt(ms) {
    if (!rec.frames.length) return;
    var idx = 0;
    for (var i = 0; i < rec.frames.length; i++) {
      if (rec.frames[i] <= ms) { idx = i; } else { break; }
    }
    if (idx === rec.idx) return;
    rec.idx = idx;
    $('recFrame').src = recFrameUrl(rec.frames[idx]);
    // 다음 몇 장은 미리 받아 두어 재생이 끊기지 않게 한다.
    for (var k = idx + 1; k <= idx + 3 && k < rec.frames.length; k++) {
      var pre = new Image();
      pre.src = recFrameUrl(rec.frames[k]);
    }
  }

  function recTick() {
    if (!rec.playing) return;
    var audio = $('recAudio');
    var ms;
    if (rec.audio && audio && audio.getAttribute('src')) {
      ms = audio.currentTime * 1000;
    } else {
      var now = Date.now();
      if (rec.lastTick) rec.pos += (now - rec.lastTick);
      rec.lastTick = now;
      ms = rec.pos;
    }
    if (ms >= rec.duration) {
      showRecFrameAt(rec.duration);
      $('recSeek').value = String(rec.duration);
      $('recTime').textContent = fmtClock(rec.duration) + ' / ' + fmtClock(rec.duration);
      stopRecPlayback(false);
      return;
    }
    $('recSeek').value = String(Math.round(ms));
    $('recTime').textContent = fmtClock(ms) + ' / ' + fmtClock(rec.duration);
    showRecFrameAt(ms);
    rec.timer = raf(recTick);
  }

  if ($('btnRecPlay')) {
    $('btnRecPlay').addEventListener('click', function () {
      if (rec.playing) { stopRecPlayback(false); return; }
      if (!rec.frames.length) { setRecMsg('재생할 사진이 없습니다.', true); return; }
      rec.playing = true;
      rec.lastTick = 0;
      $('btnRecPlay').textContent = '⏸ 멈춤';
      var audio = $('recAudio');
      if (rec.audio && audio && audio.getAttribute('src')) {
        try {
          audio.currentTime = (Number($('recSeek').value) || 0) / 1000;
          audio.play();
        } catch (e) {}
      }
      rec.timer = raf(recTick);
    });
    $('recAudio').addEventListener('ended', function () {
      rec.pos = rec.duration;
      stopRecPlayback(false);
    });
    $('recAudio').addEventListener('error', function () {
      if (!rec.audio) return;
      rec.audio = false;
      $('recAudio').style.display = 'none';
      setRecMsg('소리를 재생하지 못해 사진만 재생합니다.', true);
    });
    $('recSeek').addEventListener('input', function () {
      var ms = Number(this.value) || 0;
      rec.pos = ms;
      rec.lastTick = 0;
      var audio = $('recAudio');
      if (rec.audio && audio && audio.getAttribute('src')) {
        try { audio.currentTime = ms / 1000; } catch (e) {}
      }
      showRecFrameAt(ms);
      $('recTime').textContent = fmtClock(ms) + ' / ' + fmtClock(rec.duration);
    });
    $('btnRecReload').addEventListener('click', function () { loadRecList(); });
    $('recDetails').addEventListener('toggle', function () {
      if (this.open) loadRecList();
    });
  }

  // ---- 시작 ---------------------------------------------------------------
  updateRotateLabel();
  setShootUi(false);
  layoutVideo();
  refreshDevices(function () {
    refresh();
    if (gridMode) { renderGrid(true); startGridStreams(); }
    else connectStream(true);
  });
  setInterval(refresh, 3000);
  setInterval(function () { refreshDevices(function () { refresh(); }); }, 9000);
})();
</script>
</body>
</html>
"""


def render_login(error: str = "") -> str:
    block = '<div class="err">' + error + '</div>' if error else ""
    return LOGIN_HTML.replace("__ERROR__", block)


def render_viewer() -> str:
    return VIEWER_HTML
