"""매물장 웹 페이지(`/listings`) — 등록·수정·삭제·검색 + 표시·광고 점검 + 사진 + 홍보 문구.

대시보드(`static/index.html`)와 같은 밝은 톤·색을 쓰고, 입력은 한 줄에 여러 칸을 놓는
고밀도 배치로 하되 글씨 크기는 줄이지 않는다(사용자 선호). 화면은 서버의
`/api/listings*` 만 호출하므로, 이 페이지 자체에는 매물 데이터가 들어 있지 않다.
"""
from __future__ import annotations

from fastapi.responses import HTMLResponse

from .listings import (
    BUILDING_USES,
    COMMON_OPTIONS,
    DESCRIPTION_MAX,
    DUPLEX_OPTIONS,
    DIRECTION_BASES,
    DIRECTIONS,
    FEATURE_SUMMARY_MAX,
    HEATING_FUELS,
    HEATING_METHODS,
    ILLEGAL_BUILDING_LABELS,
    LISTING_TYPES,
    LOAN_RATIOS,
    MEMO_MAX,
    OFFICE,
    RENTAL_TYPES,
    TRADE_TYPES,
)


def _datalist_options(values: list[str]) -> str:
    return "".join(f'<option value="{value}"></option>' for value in values)


def _options(values: list[str], selected: str = "", empty: str = "") -> str:
    parts = []
    if empty:
        parts.append(f'<option value="">{empty}</option>')
    for value in values:
        mark = " selected" if value == selected else ""
        parts.append(f'<option value="{value}"{mark}>{value}</option>')
    return "".join(parts)


def _illegal_options() -> str:
    parts = []
    for value, label in ILLEGAL_BUILDING_LABELS.items():
        parts.append(f'<option value="{value}">{label}</option>')
    return "".join(parts)


def _option_chips() -> str:
    parts = []
    for name in COMMON_OPTIONS:
        parts.append(
            f'<label class="chip"><input type="checkbox" name="option" value="{name}"><span>{name}</span></label>'
        )
    return "".join(parts)


HTML = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#1b2a4a">
<title>매물장 · 미래부동산</title>
<style>
  :root{
    --bg:#f4f6fb; --card:#ffffff; --line:#e4e9f2; --line-strong:#d3dbe8;
    --text:#182033; --muted:#6d7b91; --primary:#2f6bed; --primary-dark:#1f52c4;
    --ok:#0f9d58; --ok-bg:#e7f7ee; --warn:#c77700; --warn-bg:#fff4e0;
    --danger:#d93a3f; --danger-bg:#fdecec; --info-bg:#eaf1ff; --info:#2456c9;
    --radius:14px; --shadow:0 1px 2px rgba(16,24,40,.04), 0 8px 24px rgba(16,24,40,.05);
  }
  *{box-sizing:border-box}
  html,body{margin:0;padding:0}
  body{background:var(--bg);color:var(--text);font-size:14px;line-height:1.5;
    font-family:"Pretendard","Apple SD Gothic Neo","Malgun Gothic","Noto Sans KR",system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
    -webkit-font-smoothing:antialiased;}
  a{color:var(--primary);text-decoration:none}
  button{font-family:inherit;font-size:13px;cursor:pointer}
  h1,h2,h3,h4{margin:0;font-weight:700}
  .modal{position:fixed;inset:0;background:rgba(16,24,40,.45);display:grid;place-items:center;z-index:80;padding:16px}
  .modal[hidden]{display:none}
  .modal-box{background:#fff;border-radius:16px;box-shadow:0 24px 60px rgba(16,24,40,.3);width:min(430px,100%);overflow:hidden}
  .modal-head{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:13px 16px;border-bottom:1px solid var(--line)}
  .modal-head h3{font-size:15px}
  .modal-body{padding:16px;display:flex;flex-direction:column;gap:10px}
  .modal-body label.fld span{font-size:11.5px}
  .modal-body input[type=password]{letter-spacing:.05em}
  .modal-foot{display:flex;gap:6px;justify-content:flex-end;margin-top:2px}
  .modal-msg{font-size:12px;color:var(--muted);min-height:16px;line-height:1.7;word-break:keep-all}
  .modal-msg.bad{color:var(--danger);font-weight:700}
  .modal-msg.ok{color:var(--ok);font-weight:700}
  .wrap{max-width:1320px;margin:0 auto;padding:0 20px 72px}
  .topbar{background:linear-gradient(135deg,#16233d,#243a63);color:#fff;padding:15px 0 13px;position:sticky;top:0;z-index:30;box-shadow:0 2px 12px rgba(12,22,42,.18)}
  .topbar .wrap{display:flex;align-items:center;justify-content:space-between;gap:16px;padding-bottom:0}
  .brand{display:flex;align-items:center;gap:12px;font-size:19px;font-weight:800;letter-spacing:-.2px}
  .brand .logo{width:38px;height:38px;border-radius:11px;background:rgba(255,255,255,.14);display:grid;place-items:center;font-size:19px}
  .brand small{display:block;font-size:11px;font-weight:500;color:#a8bad8;letter-spacing:.2px;margin-top:2px}
  .top-actions{display:flex;align-items:center;gap:10px;font-size:12px;color:#c4d2e8}
  .top-actions a{color:#c4d2e8;background:rgba(255,255,255,.1);padding:7px 12px;border-radius:9px}
  .top-actions a:hover{background:rgba(255,255,255,.2);color:#fff}
  .conn{display:inline-flex;align-items:center;gap:6px;padding:6px 10px;border-radius:999px;background:rgba(255,255,255,.1)}
  .conn i{width:8px;height:8px;border-radius:50%;background:#94a3b8;display:inline-block}
  .conn.ok i{background:#34d399;box-shadow:0 0 0 3px rgba(52,211,153,.22)}
  .conn.bad i{background:#f87171}

  .card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);box-shadow:var(--shadow)}
  .card + .card{margin-top:16px}
  .card-head{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px 16px;border-bottom:1px solid var(--line);flex-wrap:wrap}
  .card-head h2{font-size:15.5px}
  .card-head .sub{font-size:12px;color:var(--muted);font-weight:500;margin-top:2px}
  .card-body{padding:16px}

  .toolbar{margin-top:18px;padding:12px;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
  .toolbar input[type=search]{flex:1 1 260px;min-width:200px}
  .toolbar select{flex:0 0 auto}
  input,select,textarea{
    font-family:inherit;font-size:14px;color:var(--text);background:#fff;
    border:1px solid var(--line-strong);border-radius:9px;padding:8px 10px;outline:none;width:100%
  }
  input:focus,select:focus,textarea:focus{border-color:var(--primary);box-shadow:0 0 0 3px rgba(47,107,237,.12)}
  textarea{resize:vertical;line-height:1.55}
  #address{min-width:0}
  label.fld{display:flex;flex-direction:column;gap:3px;min-width:0}
  label.fld > span{font-size:11.5px;font-weight:700;color:var(--muted);letter-spacing:.1px}
  .btn{background:#fff;border:1px solid var(--line-strong);color:#3c4a60;padding:8px 13px;border-radius:9px;font-weight:700}
  .btn:hover{border-color:#b9c5d8;color:var(--text)}
  .btn.primary{background:var(--primary);border-color:var(--primary);color:#fff}
  .btn.primary:hover{background:var(--primary-dark);border-color:var(--primary-dark)}
  .btn.danger{background:var(--danger-bg);border-color:#f3c9ca;color:var(--danger)}
  .btn.mini{padding:4px 9px;font-size:12px;border-radius:7px}
  .btn:disabled{opacity:.55;cursor:default}

  .grid2{display:grid;grid-template-columns:1.05fr 1.2fr;gap:16px;margin-top:16px;align-items:start}
  @media(max-width:1080px){.grid2{grid-template-columns:1fr}}
  .table-wrap{overflow-x:auto}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th,td{padding:10px 10px;text-align:left;border-bottom:1px solid var(--line);vertical-align:middle}
  th{font-size:11.5px;color:var(--muted);font-weight:700;background:#fafbfe;white-space:nowrap}
  tr:last-child td{border-bottom:none}
  tbody tr{cursor:pointer}
  tbody tr:hover{background:#f8faff}
  tbody tr.sel{background:#eef4ff}
  td.num{font-variant-numeric:tabular-nums;white-space:nowrap}
  /* 매물 목록 표 — 카드 폭이 좁아도 열이 1글자 폭으로 찌그러져 행이 길쭉해지지 않게 한다.
     제목은 2줄·주소는 1줄로 자르고, 가격·면적은 두 줄로 나눠 열 폭을 줄인다. */
  #tbl{min-width:560px;table-layout:auto}
  #tbl th,#tbl td{padding:9px 8px}
  #tbl td.c-title b{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;word-break:keep-all;line-height:1.35}
  #tbl td.c-title .hint{display:-webkit-box;-webkit-line-clamp:1;-webkit-box-orient:vertical;overflow:hidden;word-break:keep-all;line-height:1.5;margin-top:2px}
  #tbl td.c-price,#tbl td.c-area{font-size:12.5px;line-height:1.45}
  #tbl td.c-price span,#tbl td.c-area span{display:block;white-space:nowrap}
  #tbl td.c-price span:first-child{font-weight:700}
  #tbl td.c-price span+span,#tbl td.c-area span+span{color:var(--muted)}
  /* 정렬: 헤더 클릭(매물·가격·면적·층)과 카드 상단 드롭다운이 같은 정렬 상태를 쓴다. */
  #tbl th.sortable{cursor:pointer;user-select:none}
  #tbl th.sortable:hover{color:var(--primary)}
  #tbl th.sortable.on{color:var(--primary)}
  #tbl th.sortable .arrow{font-size:10px;margin-left:2px}
  .list-tools{display:flex;align-items:center;gap:6px;min-width:0}
  #sortBy{width:auto;max-width:150px;font-size:12.5px;font-weight:700;padding:5px 8px;border-radius:8px;color:#3c4a60}
  /* 목록 카드가 표의 최소폭 때문에 옆 폼 카드를 밀어내지 않게 한다(넘치면 표 안에서 스크롤). */
  .grid2 > .card{min-width:0}
  .muted{color:var(--muted)}
  .empty{padding:32px 12px;text-align:center;color:var(--muted);font-size:13px}
  .badge{display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:999px;font-size:11.5px;font-weight:700;white-space:nowrap}
  .b-ok{background:var(--ok-bg);color:var(--ok)}
  .b-warn{background:var(--warn-bg);color:var(--warn)}
  .b-danger{background:var(--danger-bg);color:var(--danger)}
  .b-gray{background:#eef1f6;color:#5a6a80}
  .b-info{background:var(--info-bg);color:var(--info)}

  .form-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:9px 10px}
  .form-grid .s2{grid-column:span 2}
  .form-grid .s4{grid-column:1/-1}
  @media(max-width:720px){.form-grid{grid-template-columns:repeat(2,minmax(0,1fr))} .form-grid .s2{grid-column:span 2}}
  .sect{margin:14px 0 6px;font-size:12px;font-weight:800;color:#3c4a60;letter-spacing:.2px;border-top:1px dashed var(--line);padding-top:12px}
  .sect:first-child{margin-top:0;border-top:none;padding-top:0}
  .chips{display:flex;flex-wrap:wrap;gap:6px}
  .chip{display:inline-flex;align-items:center;gap:5px;border:1px solid var(--line-strong);border-radius:999px;padding:4px 10px;font-size:12.5px;background:#fff;cursor:pointer}
  .chip input{margin:0;width:auto}
  .chip:has(input:checked){background:var(--info-bg);border-color:#bcd0fb;color:var(--info);font-weight:700}
  .mgmt-row{display:grid;grid-template-columns:1fr 110px 34px;gap:6px;align-items:center;margin-bottom:6px}
  .mgmt-row button{width:34px;height:34px;border-radius:8px;border:1px solid var(--line-strong);background:#fff;color:var(--danger)}
  .row-actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:14px}
  .hint{font-size:11.5px;color:var(--muted)}
  .desc-head{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px}
  .desc-head .left{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
  #descCount.ok{color:var(--muted)}
  #descCount.over{color:var(--danger);font-weight:800}
  .fld-label{font-size:11.5px;font-weight:700;color:var(--muted);letter-spacing:.1px}
  .char-count{font-size:11.5px;color:var(--muted)}
  .char-count.over{color:var(--danger);font-weight:800}

  .checks{display:flex;flex-direction:column;gap:6px;margin-top:10px}
  .check-row{display:flex;gap:8px;align-items:flex-start;font-size:12.8px;padding:7px 9px;border-radius:9px;background:#fafbfe;border:1px solid var(--line)}
  .check-row .dot{width:8px;height:8px;border-radius:50%;margin-top:5px;flex:0 0 8px;background:#c6cfdd}
  .check-row.error{background:#fff6f6;border-color:#f6d5d6}
  .check-row.error .dot{background:var(--danger)}
  .check-row.warning{background:#fffbf1;border-color:#f4e3c4}
  .check-row.warning .dot{background:var(--warn)}
  .check-row.ok .dot{background:var(--ok)}
  .check-row.info .dot{background:var(--info)}
  .check-row b{font-weight:700}
  .check-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:13px;font-weight:700}
  .footer-box{margin-top:8px;background:#f6f8fd;border:1px solid #e5ebf8;border-radius:10px;padding:9px 10px;font-size:12px;color:#3c4a60;word-break:break-all}

  .photos{display:flex;flex-wrap:wrap;gap:8px;margin-top:8px}
  .thumb{position:relative;width:96px;height:96px;border-radius:10px;overflow:hidden;border:1px solid var(--line-strong);background:#eef1f6}
  .thumb img{width:100%;height:100%;object-fit:cover;display:block}
  .thumb button{position:absolute;top:3px;right:3px;width:22px;height:22px;border-radius:50%;border:none;background:rgba(20,28,44,.72);color:#fff;font-size:13px;line-height:1;display:grid;place-items:center}
  .thumb .pending{position:absolute;bottom:0;left:0;right:0;background:rgba(20,28,44,.66);color:#fff;font-size:10px;text-align:center;padding:1px}
  .upload{border:1px dashed var(--line-strong);border-radius:10px;padding:10px;background:#fbfcff;margin-top:8px}
  .upload input[type=file]{border:none;padding:0;background:transparent}
  .toast{position:fixed;left:50%;bottom:26px;transform:translateX(-50%) translateY(20px);background:#16233d;color:#fff;
    padding:10px 16px;border-radius:10px;font-size:13px;box-shadow:0 10px 30px rgba(16,24,40,.25);opacity:0;transition:.2s;z-index:90;pointer-events:none}
  .toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
  .toast.bad{background:#a4232a}
  .gen-info{margin-top:6px;font-size:11.5px;color:var(--info);min-height:16px}

  /* 공적장부 4종 */
  .rec{border:1px solid var(--line);border-radius:11px;padding:10px;background:#fbfcff;margin-bottom:8px}
  .rec-head{display:flex;align-items:center;gap:8px;justify-content:space-between;flex-wrap:wrap;margin-bottom:8px}
  .rec-head b{font-size:13px}
  .rec-head .files{display:flex;gap:4px;flex-wrap:wrap}
  .rec-fields{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px 8px}
  @media(max-width:720px){.rec-fields{grid-template-columns:repeat(2,minmax(0,1fr))}}
  .rec-fields label{display:flex;flex-direction:column;gap:2px;min-width:0}
  .rec-fields span{font-size:11px;color:var(--muted);font-weight:700}
  .rec-fields input{font-size:12.5px;padding:5px 8px;border-radius:7px}
  .rec-actions{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px;align-items:center}
  .rec-text{width:100%;margin-top:6px;font-size:12.5px;padding:6px 8px;border-radius:8px;display:none}
  .rec-text.open{display:block}
  .rec-docs{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}
  .rec-doc{display:inline-flex;align-items:center;gap:6px;background:#fff;border:1px solid var(--line-strong);border-radius:999px;padding:3px 9px;font-size:11.5px}
  .rec-doc button{border:none;background:transparent;color:var(--danger);font-size:11px;cursor:pointer}
  .rec-doc .pending{color:var(--warn);font-weight:700}
</style>
</head>
<body>
<header class="topbar">
  <div class="wrap">
    <div class="brand"><span class="logo">🏢</span><div>미래부동산 매물장<small>__OFFICE_NAME__ · __OFFICE_PHONE__</small></div></div>
    <div class="top-actions">
      <span class="conn" id="conn"><i></i><span id="connText">서버 확인 중</span></span>
      <a href="#" id="btnPw">🔑 비밀번호 변경</a>
      <a href="#" id="btnLogout">로그아웃</a>
    </div>
  </div>
</header>

<main class="wrap">
  <div class="card toolbar">
    <input type="search" id="q" placeholder="주소 · 제목 · 동/호수 검색">
    <select id="fTrade" style="max-width:130px">__TRADE_OPTIONS__</select>
    <select id="fType" style="max-width:130px">__TYPE_OPTIONS__</select>
    <button class="btn primary" id="btnNew">+ 새 매물</button>
    <span class="hint" id="listCount"></span>
  </div>

  <div class="grid2">
    <section class="card">
      <div class="card-head">
        <div><h2>매물 목록</h2><div class="sub" id="listSub">최근 수정 순</div></div>
        <div class="list-tools">
          <select id="sortBy" aria-label="매물 정렬" title="정렬 기준">
            <option value="recent">최근 수정 순</option>
            <option value="name-asc">매물명 · 호수 순</option>
            <option value="name-desc">매물명 · 호수 역순</option>
            <option value="deposit-asc">보증금 낮은 순</option>
            <option value="deposit-desc">보증금 높은 순</option>
            <option value="rent-asc">월세 낮은 순</option>
            <option value="rent-desc">월세 높은 순</option>
            <option value="area-desc">전용면적 넓은 순</option>
            <option value="area-asc">전용면적 좁은 순</option>
            <option value="floor-desc">층 높은 순</option>
            <option value="floor-asc">층 낮은 순</option>
          </select>
          <button class="btn mini" id="btnReload">새로고침</button>
        </div>
      </div>
      <div class="table-wrap">
        <table id="tbl">
          <thead><tr><th class="sortable" data-sort="name" title="클릭해 정렬">매물<span class="arrow"></span></th><th>거래</th><th class="sortable" data-sort="deposit" title="클릭해 정렬(보증금 기준)">가격<span class="arrow"></span></th><th class="sortable" data-sort="area" title="클릭해 정렬(전용면적 기준)">면적<span class="arrow"></span></th><th class="sortable" data-sort="floor" title="클릭해 정렬">층<span class="arrow"></span></th><th>사진</th><th>점검</th></tr></thead>
          <tbody id="tbody"><tr><td colspan="7" class="empty">불러오는 중…</td></tr></tbody>
        </table>
      </div>
    </section>

    <section class="card" id="formCard">
      <div class="card-head">
        <div><h2 id="formTitle">새 매물 등록</h2><div class="sub" id="formSub">주소를 먼저 적으면 홍보 문구를 자동으로 만들 수 있습니다.</div></div>
        <div style="display:flex;gap:6px">
          <button class="btn mini" id="btnClear">비우기</button>
        </div>
      </div>
      <div class="card-body">
        <form id="form" autocomplete="off" onsubmit="return false">
          <div class="form-grid">
            <div class="sect s4">기본 · 상태</div>
            <label class="fld"><span>내매물번호</span><input name="internal_no" id="internal_no" placeholder="예: 4"></label>
            <label class="fld"><span>매물 종류</span><select name="listing_type" id="listing_type">__LISTING_TYPES__</select></label>
            <label class="fld"><span>거래 구분</span><select name="trade_type" id="trade_type">__TRADE_TYPES__</select></label>
            <label class="fld"><span>임대 구분</span><select name="rental_type" id="rental_type">__RENTAL_TYPES__</select></label>
            <label class="fld s2"><span>매물 제목</span><input name="title" id="title" placeholder="비우면 주소로 자동 생성"></label>
            <label class="fld"><span>입주가능일</span><input name="move_in_date" id="move_in_date" placeholder="2027-01-05"></label>
            <label class="chip" style="align-self:end;margin-bottom:2px"><input type="checkbox" id="move_in_immediate" name="move_in_immediate"><span>즉시입주</span></label>
            <label class="fld s2"><span>위반건축물 여부 (건축물대장 확인)</span><select name="is_illegal_building" id="is_illegal_building">__ILLEGAL__</select></label>

            <div class="sect s4">소재지 주소</div>
            <div class="s2" style="display:flex;flex-direction:column;gap:3px;min-width:0">
              <span class="fld-label">소재지 주소</span>
              <div style="display:flex;gap:6px;align-items:center">
                <input name="address" id="address" placeholder="서울 성동구 사근동 49">
                <button type="button" class="btn mini primary" id="btnLookup" style="flex:0 0 auto;white-space:nowrap;padding:8px 10px">🔍 건축물·토지 조회</button>
              </div>
              <div class="gen-info" id="lookupInfo" style="min-height:0"></div>
            </div>
            <label class="fld"><span>동</span><input name="dong_name" id="dong_name" placeholder="없으면 비움" title="동 이름·번호. 빌라처럼 동이 없으면 비워 두세요."></label>
            <label class="fld"><span>호수</span><input name="ho_name" id="ho_name" placeholder="예: 301" title="호수 (예: 301)"></label>

            <div class="sect s4">기본정보</div>
            <label class="fld s2"><span>건물명</span><input name="building_name" id="building_name" placeholder="예: 한양빌라"></label>
            <label class="fld s2"><span>건물위치</span><input name="building_location" id="building_location" placeholder="예: 사근동 49"></label>
            <label class="fld"><span>해당층</span><input name="floor" id="floor" placeholder="3 (반지하·옥탑도 그대로)"></label>
            <label class="fld"><span>지상 총층수</span><input name="total_floors" id="total_floors" placeholder="5"></label>
            <label class="fld"><span>방향</span><select name="direction" id="direction">__DIRECTIONS__</select></label>
            <label class="fld"><span>방향 기준</span><select name="direction_basis" id="direction_basis">__DIRECTION_BASES__</select></label>
            <label class="fld"><span>방 수</span><input name="rooms" id="rooms" type="number" min="0" step="1" placeholder="2"></label>
            <label class="fld"><span>욕실 수</span><input name="bathrooms" id="bathrooms" type="number" min="0" step="1" placeholder="1"></label>

            <div class="sect s4">금액정보</div>
            <label class="fld"><span>보증금 / 매매가 (만원)</span><input name="deposit" id="deposit" type="number" min="0" step="1" placeholder="1000"></label>
            <label class="fld"><span>월세 (만원)</span><input name="monthly_rent" id="monthly_rent" type="number" min="0" step="1" placeholder="50"></label>
            <label class="fld"><span>융자금 (만원)</span><input name="loan_amount" id="loan_amount" type="number" min="0" step="1" placeholder="0"></label>
            <label class="fld"><span>융자금 비율</span><input name="loan_ratio" id="loan_ratio" list="loanRatioList" placeholder="융자금 없음"></label>
            <label class="fld"><span>관리비 (만원)</span><input name="mgmt_fee" id="mgmt_fee" type="number" min="0" step="0.1" placeholder="8"></label>
            <label class="chip" style="align-self:end;margin-bottom:2px"><input type="checkbox" id="mgmt_is_fixed" checked><span>관리비 정액</span></label>
            <div class="s4">
              <div class="hint" style="margin-bottom:5px">관리비 포함 비목 — 10만원 이상이면 비목별 금액까지 표시해야 합니다.</div>
              <div id="mgmtList"></div>
              <button type="button" class="btn mini" id="btnAddMgmt">+ 비목 추가</button>
            </div>

            <div class="sect s4">면적정보</div>
            <label class="fld s2"><span>공급면적 (㎡)</span><input name="supply_area" id="supply_area" type="number" min="0" step="0.01" placeholder="52.3"></label>
            <label class="fld s2"><span>전용면적 (㎡)</span><input name="exclusive_area" id="exclusive_area" type="number" min="0" step="0.01" placeholder="39.6"></label>

            <div class="sect s4">기타정보</div>
            <label class="fld"><span>승강기</span><select name="elevator" id="elevator"><option value=""></option><option>있음</option><option>없음</option></select></label>
            <label class="fld"><span>주차</span><input name="parking" id="parking" placeholder="1대 가능 / 불가"></label>
            <label class="fld"><span>가구당 주차 (대)</span><input name="household_parking" id="household_parking" type="number" min="0" step="0.1" placeholder="0.0"></label>
            <label class="fld"><span>난방방식</span><select name="heating_method" id="heating_method">__HEATING_METHODS__</select></label>
            <label class="fld"><span>난방연료</span><select name="heating_fuel" id="heating_fuel">__HEATING_FUELS__</select></label>
            <label class="fld"><span>복층여부</span><select name="duplex" id="duplex">__DUPLEX_OPTIONS__</select></label>
            <label class="fld"><span>건축물용도</span><input name="building_use" id="building_use" list="buildingUseList" placeholder="예: 단독주택"></label>
            <label class="fld"><span>사용승인일</span><input name="approval_date" id="approval_date" placeholder="2015-03-02"></label>

            <div class="sect s4">매물특징 · 설명 · 메모</div>
            <div class="s4">
              <div class="desc-head">
                <span class="fld-label">매물특징 &lt;주요내용&gt; — 40자 이내</span>
                <span class="char-count ok" id="featCount">0 / 40자</span>
              </div>
              <input name="feature_summary" id="feature_summary" maxlength="40" placeholder="예: 한양대역 3분 역세권, 리모델링 깨끗한 투룸">
            </div>
            <div class="s4">
              <div class="desc-head">
                <div class="left">
                  <span class="fld-label">매물설명 &lt;상세내용&gt;</span>
                  <select id="genTarget" style="max-width:150px">
                    <option value="대학생·직장인">대학생·직장인</option>
                    <option value="대학생">대학생</option>
                    <option value="직장인">직장인</option>
                    <option value="1인가구">1인가구</option>
                    <option value="신혼부부">신혼부부</option>
                    <option value="가족">가족</option>
                  </select>
                  <button type="button" class="btn mini primary" id="btnGen">✨ 주소 기반 홍보 문구 자동 생성</button>
                </div>
                <span class="char-count ok" id="descCount">0 / 1,000자</span>
              </div>
              <textarea name="description" id="description" rows="7" placeholder="[제목] … [교통·입지] … [매물 정보] …"></textarea>
              <div class="gen-info" id="genInfo"></div>
            </div>
            <div class="s4">
              <div class="desc-head">
                <span class="fld-label">비공개 메모 — 1,500자 이내 (비밀번호·임대인 연락처 — 광고에 나가지 않습니다)</span>
                <span class="char-count ok" id="memoCount">0 / 1,500자</span>
              </div>
              <textarea name="memo" id="memo" maxlength="1500" rows="2"></textarea>
            </div>

            <div class="sect s4">공개 옵션</div>
            <div class="chips s4">
              <label class="chip"><input type="checkbox" id="show_on_map" name="show_on_map"><span>지도에 표시</span></label>
              <label class="chip"><input type="checkbox" id="floor_as_tier" name="floor_as_tier"><span>층을 저·중·고로 표시</span></label>
            </div>

            <div class="sect s4">📑 공적장부 4종 관리 &amp; 자동 채우기 <span class="hint" style="font-weight:500">— 문서를 올리면 면적·층수·위반건축물 같은 값을 읽어 매물 칸에 넣습니다.</span></div>
            <div class="s4" id="recordsWrap"></div>
            <div class="s4 gen-info" id="recInfo"></div>

            <div class="sect s4">옵션</div>
            <div class="chips s4">__OPTION_CHIPS__</div>

            <div class="sect s4">사진</div>
            <div class="s4 upload">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
                <b style="font-size:12.5px">사진</b>
                <span class="hint" id="photoHint">여러 장 선택 가능 · JPG · PNG · WEBP · GIF · 장당 12MB</span>
              </div>
              <input type="file" id="photoInput" accept="image/*" multiple>
              <div class="photos" id="thumbs"></div>
            </div>
          </div>
          <datalist id="loanRatioList">__LOAN_RATIO_LIST__</datalist>
          <datalist id="buildingUseList">__BUILDING_USE_LIST__</datalist>

          <div class="row-actions">
            <button type="button" class="btn primary" id="btnSave">저장</button>
            <button type="button" class="btn" id="btnCheck">필수 항목 점검</button>
            <button type="button" class="btn danger" id="btnDelete" style="margin-left:auto" hidden>삭제</button>
          </div>
        </form>

        <div id="checkWrap" hidden>
          <div class="sect">표시·광고 점검 결과</div>
          <div class="check-head" id="checkHead"></div>
          <div class="checks" id="checkList"></div>
          <div class="footer-box" id="officeBox"></div>
        </div>
      </div>
    </section>
  </div>
</main>
<div class="toast" id="toast"></div>

<div class="modal" id="pwModal" hidden>
  <div class="modal-box">
    <div class="modal-head">
      <h3>🔑 비밀번호 변경</h3>
      <button type="button" class="btn mini" id="pwClose">닫기</button>
    </div>
    <div class="modal-body">
      <label class="fld"><span>현재 비밀번호</span><input type="password" id="pwCurrent" autocomplete="current-password"></label>
      <label class="fld"><span>새 비밀번호 (6자 이상)</span><input type="password" id="pwNew" autocomplete="new-password"></label>
      <label class="fld"><span>새 비밀번호 확인</span><input type="password" id="pwNew2" autocomplete="new-password"></label>
      <div class="modal-msg" id="pwMsg">바꾸면 다른 기기·브라우저의 매물장 로그인은 모두 풀립니다(확장프로그램은 설정에서 새 비밀번호를 다시 넣어 주세요).</div>
      <div class="modal-foot">
        <button type="button" class="btn" id="pwCancel">취소</button>
        <button type="button" class="btn primary" id="pwSave">비밀번호 변경</button>
      </div>
    </div>
  </div>
</div>

<script>
const MAX_DESC = __DESC_MAX__;
const MAX_FEAT = __FEATURE_MAX__;
const MAX_MEMO = __MEMO_MAX__;
const state = { listings: [], current: null, photos: [], draft: [], check: null, documents: {}, draftRecords: [], sort: 'recent' };

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const num = (v) => (v === '' || v === null || v === undefined) ? null : Number(v);

let toastTimer = null;
function toast(message, bad) {
  const el = $('toast');
  el.textContent = message;
  el.className = 'toast show' + (bad ? ' bad' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast'; }, 2600);
}

async function api(path, options) {
  const res = await fetch(path, Object.assign({headers: {'Content-Type': 'application/json'}}, options || {}));
  let body = null;
  try { body = await res.json(); } catch (e) { body = null; }
  if (res.status === 401) {
    // 세션이 끝났거나 비밀번호가 바뀌었으면 로그인 화면으로 돌려보낸다.
    toast('로그인이 풀렸습니다. 비밀번호를 다시 넣어 주세요.', true);
    setTimeout(() => { location.href = '/listings'; }, 800);
    throw new Error('로그인이 필요합니다.');
  }
  if (!res.ok) {
    const detail = body && body.detail ? (typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)) : ('HTTP ' + res.status);
    throw new Error(detail);
  }
  return body || {};
}

/* ── 🔑 비밀번호 변경 · 로그아웃 ─────────────────── */
function openPw() {
  $('pwCurrent').value = '';
  $('pwNew').value = '';
  $('pwNew2').value = '';
  $('pwMsg').className = 'modal-msg';
  $('pwMsg').textContent = '바꾸면 다른 기기·브라우저의 매물장 로그인은 모두 풀립니다(확장프로그램은 설정에서 새 비밀번호를 다시 넣어 주세요).';
  $('pwModal').hidden = false;
  $('pwCurrent').focus();
}
function closePw() { $('pwModal').hidden = true; }

async function savePw() {
  const current = $('pwCurrent').value.trim();
  const next = $('pwNew').value.trim();
  const again = $('pwNew2').value.trim();
  const msg = $('pwMsg');
  msg.className = 'modal-msg bad';
  if (!current) { msg.textContent = '현재 비밀번호를 입력하세요.'; return; }
  if (next.length < 6) { msg.textContent = '새 비밀번호는 6자 이상이어야 합니다.'; return; }
  if (next !== again) { msg.textContent = '새 비밀번호 확인이 서로 다릅니다.'; return; }
  if (next === current) { msg.textContent = '새 비밀번호가 지금 비밀번호와 같습니다.'; return; }
  $('pwSave').disabled = true;
  try {
    const res = await api('/api/listings/auth/change-password', {
      method: 'POST',
      body: JSON.stringify({current_password: current, new_password: next})
    });
    closePw();
    toast(res.message || '비밀번호를 바꿨습니다.');
  } catch (e) {
    msg.textContent = e.message;
  } finally {
    $('pwSave').disabled = false;
  }
}

/* ── 목록 ─────────────────────────────────────────── */
function priceOf(item) {
  if (item.price_text) return item.price_text;
  return '-';
}

// "2,600만원 / 월세 43만원" 처럼 ' / ' 로 나뉜 값을 두 줄로 보여 준다(열 폭이 좁아도 안 찌그러지게).
function twoLine(text) {
  if (!text) return '-';
  return String(text).split(' / ').map(function (part) { return '<span>' + esc(part) + '</span>'; }).join('');
}

function badgeFor(item) {
  if (!item.check_errors && !item.check_warnings) return '<span class="badge b-ok">확인</span>';
  if (item.check_errors) return '<span class="badge b-danger">필수 ' + item.check_errors + '</span>';
  return '<span class="badge b-warn">확인 ' + item.check_warnings + '</span>';
}

/* ── 목록 정렬 ─────────────────────────────────────── */
const SORT_LABELS = {
  'recent': '최근 수정 순',
  'name-asc': '매물명 · 호수 순',
  'name-desc': '매물명 · 호수 역순',
  'deposit-asc': '보증금 낮은 순',
  'deposit-desc': '보증금 높은 순',
  'rent-asc': '월세 낮은 순',
  'rent-desc': '월세 높은 순',
  'area-desc': '전용면적 넓은 순',
  'area-asc': '전용면적 좁은 순',
  'floor-desc': '층 높은 순',
  'floor-asc': '층 낮은 순'
};

function toNumber(value) {
  if (value === null || value === undefined || value === '') return null;
  const n = Number(String(value).replace(/,/g, '').trim());
  return isNaN(n) ? null : n;
}

function floorNumber(item) {
  const raw = String(item && item.floor !== null && item.floor !== undefined ? item.floor : '').trim();
  if (!raw) return null;
  const found = raw.match(/-?\\d+(?:\\.\\d+)?/);
  if (!found) return null;
  let n = Number(found[0]);
  if (/지하/i.test(raw) && n > 0) n = -n;
  return n;
}

function listingNameKey(item) {
  return [item.title || '', item.dong_ho || ''].filter(Boolean).join(' ');
}

function compareNatural(a, b) {
  return String(a || '').localeCompare(String(b || ''), 'ko', {numeric: true, sensitivity: 'base'});
}

function sortValue(item, key) {
  if (key === 'deposit') return toNumber(item.deposit);
  if (key === 'rent') return toNumber(item.monthly_rent);
  if (key === 'area') return toNumber(item.exclusive_area);
  if (key === 'floor') return floorNumber(item);
  return null;
}

function sortedListings() {
  const list = state.listings.slice();
  const sort = state.sort || 'recent';
  if (sort === 'recent') return list;
  const dash = sort.indexOf('-');
  const key = dash === -1 ? sort : sort.slice(0, dash);
  const dir = dash === -1 ? 'asc' : sort.slice(dash + 1);
  const sign = dir === 'desc' ? -1 : 1;
  list.sort((a, b) => {
    if (key === 'name') {
      const byName = compareNatural(listingNameKey(a), listingNameKey(b));
      if (byName) return sign * byName;
    } else {
      const av = sortValue(a, key);
      const bv = sortValue(b, key);
      // 값이 없는 매물은 오름차순·내림차순 모두 맨 뒤로 보낸다.
      if (av === null && bv === null) { /* 아래 공통 기준으로 */ }
      else if (av === null) return 1;
      else if (bv === null) return -1;
      else if (av !== bv) return sign * (av < bv ? -1 : 1);
      if (key === 'deposit') {
        const ar = toNumber(a.monthly_rent);
        const br = toNumber(b.monthly_rent);
        if (ar !== null && br !== null && ar !== br) return ar < br ? -1 : 1;
      }
    }
    // 같은 값이면 매물명·호수 순으로 안정되게
    const tie = compareNatural(listingNameKey(a), listingNameKey(b));
    if (tie) return tie;
    return (a.id || 0) - (b.id || 0);
  });
  return list;
}

function updateSortUI() {
  const sort = state.sort || 'recent';
  const select = $('sortBy');
  if (select && select.value !== sort) select.value = sort;
  const label = $('listSub');
  if (label) label.textContent = SORT_LABELS[sort] || '최근 수정 순';
  const dash = sort.indexOf('-');
  const key = dash === -1 ? '' : sort.slice(0, dash);
  const dir = dash === -1 ? '' : sort.slice(dash + 1);
  document.querySelectorAll('#tbl th.sortable').forEach((th) => {
    const on = th.dataset.sort === key;
    th.classList.toggle('on', on);
    const arrow = th.querySelector('.arrow');
    if (arrow) arrow.textContent = on ? (dir === 'desc' ? '▼' : '▲') : '';
  });
}

function setSort(value) {
  state.sort = SORT_LABELS[value] ? value : 'recent';
  renderList();
}

function toggleSort(key) {
  const sort = state.sort || 'recent';
  const dash = sort.indexOf('-');
  const curKey = dash === -1 ? '' : sort.slice(0, dash);
  const curDir = dash === -1 ? '' : sort.slice(dash + 1);
  if (curKey === key) {
    state.sort = key + '-' + (curDir === 'asc' ? 'desc' : 'asc');
  } else {
    state.sort = key + '-asc';
  }
  renderList();
}

function renderList() {
  const tbody = $('tbody');
  updateSortUI();
  if (!state.listings.length) {
    tbody.innerHTML = '<tr><td colspan="7" class="empty">등록된 매물이 없습니다.<br>오른쪽 폼에서 첫 매물을 등록하세요.</td></tr>';
    $('listCount').textContent = '';
    return;
  }
  tbody.innerHTML = sortedListings().map((item) => {
    const sel = state.current && state.current.id === item.id ? ' class="sel"' : '';
    const sub = [item.listing_type, item.full_address || item.address].filter(Boolean).join(' · ');
    return '<tr data-id="' + item.id + '"' + sel + '>' +
      '<td class="c-title" title="' + esc(item.title || '(제목 없음)') + (sub ? ' · ' + esc(sub) : '') + '">' +
        '<b>' + esc(item.title || '(제목 없음)') + '</b><div class="hint">' + esc(sub) + '</div></td>' +
      '<td class="num">' + esc(item.trade_type) + '</td>' +
      '<td class="num c-price">' + twoLine(priceOf(item)) + '</td>' +
      '<td class="num c-area">' + twoLine(item.area_text || '-') + '</td>' +
      '<td class="num">' + esc(item.floor ? item.floor + (item.total_floors ? '/' + item.total_floors : '') + '층' : '-') + '</td>' +
      '<td class="num">' + (item.photo_count ? item.photo_count + '장' : '-') + '</td>' +
      '<td>' + badgeFor(item) + '</td></tr>';
  }).join('');
  $('listCount').textContent = state.listings.length + '건';
  tbody.querySelectorAll('tr[data-id]').forEach((tr) => {
    tr.addEventListener('click', () => selectListing(Number(tr.dataset.id)));
  });
}

async function loadList() {
  const params = new URLSearchParams();
  const q = $('q').value.trim();
  if (q) params.set('q', q);
  if ($('fTrade').value) params.set('trade_type', $('fTrade').value);
  if ($('fType').value) params.set('listing_type', $('fType').value);
  try {
    const data = await api('/api/listings?' + params.toString());
    state.listings = data.listings || [];
    setConn(true);
  } catch (e) {
    state.listings = [];
    setConn(false);
    toast('매물 목록을 불러오지 못했습니다: ' + e.message, true);
  }
  renderList();
}

function setConn(ok) {
  const el = $('conn');
  el.className = 'conn ' + (ok ? 'ok' : 'bad');
  $('connText').textContent = ok ? '서버 연결됨' : '서버 연결 실패';
}

/* ── 폼 ───────────────────────────────────────────── */
function setValue(name, value) {
  const el = document.getElementById(name);
  if (!el) return;
  if (el.type === 'checkbox') { el.checked = !!value; return; }
  el.value = (value === null || value === undefined) ? '' : value;
}

/* 동·호수 칸을 따로 받아 DB `dong_ho` 한 칸("103동 301호")으로 합친다. */
function splitDongHo(value) {
  const raw = String(value === null || value === undefined ? '' : value).trim();
  if (!raw) return {dong: '', ho: ''};
  if (raw.indexOf('동') !== -1) {
    const parts = raw.split('동');
    return {dong: parts[0].trim(), ho: parts.slice(1).join('동').replace(/호/g, '').trim()};
  }
  return {dong: '', ho: raw.replace(/호/g, '').trim()};
}

/* 끝에 붙은 '동'·'호'를 떼고 앞뒤 공백을 지운다("103동"→"103"). */
function stripDongHoSuffix(value, suffix) {
  const text = String(value === null || value === undefined ? '' : value).trim();
  return text.endsWith(suffix) ? text.slice(0, -suffix.length).trim() : text;
}

function joinDongHo(dong, ho) {
  const d = stripDongHoSuffix(dong, '동');
  const h = stripDongHoSuffix(ho, '호');
  return [d ? d + '동' : '', h ? h + '호' : ''].filter(Boolean).join(' ');
}

function clearForm() {
  state.current = null;
  state.photos = [];
  state.draft = [];
  state.check = null;
  state.documents = {};
  state.draftRecords = [];
  $('form').reset();
  setValue('trade_type', '월세');
  $('mgmt_is_fixed').checked = true;
  $('mgmtList').innerHTML = '';
  renderRecords({}, {});
  $('recInfo').textContent = '';
  $('formTitle').textContent = '새 매물 등록';
  $('formSub').textContent = '주소를 먼저 적으면 홍보 문구를 자동으로 만들 수 있습니다.';
  $('btnDelete').hidden = true;
  $('checkWrap').hidden = true;
  $('genInfo').textContent = '';
  $('lookupInfo').textContent = '';
  $('photoInput').value = '';
  renderPhotos();
  updateDescCount();
  updateFeatCount();
  updateMemoCount();
  renderList();
}

function fillForm(item) {
  ['title','listing_type','trade_type','address','floor','total_floors','direction','direction_basis',
   'rooms','bathrooms','exclusive_area','supply_area','deposit','monthly_rent','mgmt_fee','approval_date','parking',
   'elevator','move_in_date','is_illegal_building','feature_summary','description','memo',
   'internal_no','rental_type','building_name','building_location','loan_amount','loan_ratio',
   'heating_method','heating_fuel','household_parking','duplex','building_use'].forEach((key) => setValue(key, item[key]));
  $('move_in_immediate').checked = !!item.move_in_immediate;
  $('show_on_map').checked = !!item.show_on_map;
  $('floor_as_tier').checked = !!item.floor_as_tier;
  const dongHo = splitDongHo(item.dong_ho);
  setValue('dong_name', dongHo.dong);
  setValue('ho_name', dongHo.ho);
  $('mgmt_is_fixed').checked = !!item.mgmt_is_fixed;
  document.querySelectorAll('input[name=option]').forEach((box) => { box.checked = (item.options || []).includes(box.value); });
  $('mgmtList').innerHTML = '';
  (item.mgmt_items || []).forEach((entry) => addMgmtRow(entry.name, entry.amount));
  state.photos = item.photos || [];
  state.draft = [];
  state.documents = item.record_documents || {};
  state.draftRecords = [];
  renderRecords(item.public_records || {}, state.documents);
  $('recInfo').textContent = '';
  $('formTitle').textContent = '매물 수정 · #' + item.id;
  $('formSub').textContent = item.title || '';
  $('btnDelete').hidden = false;
  $('photoInput').value = '';
  renderPhotos();
  updateDescCount();
  updateFeatCount();
  updateMemoCount();
  $('genInfo').textContent = '';
}

function addMgmtRow(name, amount) {
  const row = document.createElement('div');
  row.className = 'mgmt-row';
  row.innerHTML = '<input placeholder="비목 (예: 청소비)" value="' + esc(name || '') + '">' +
    '<input type="number" min="0" step="0.1" placeholder="금액(만원)" value="' + (amount === null || amount === undefined ? '' : amount) + '">' +
    '<button type="button" title="비목 삭제">✕</button>';
  row.querySelector('button').addEventListener('click', () => row.remove());
  $('mgmtList').appendChild(row);
}

function collectForm() {
  const payload = {
    title: $('title').value.trim(),
    listing_type: $('listing_type').value,
    trade_type: $('trade_type').value,
    address: $('address').value.trim(),
    dong_ho: joinDongHo($('dong_name').value, $('ho_name').value),
    floor: $('floor').value.trim(),
    total_floors: $('total_floors').value.trim(),
    direction: $('direction').value,
    direction_basis: $('direction_basis').value,
    rooms: num($('rooms').value),
    bathrooms: num($('bathrooms').value),
    exclusive_area: num($('exclusive_area').value),
    supply_area: num($('supply_area').value),
    deposit: num($('deposit').value),
    monthly_rent: num($('monthly_rent').value),
    mgmt_fee: num($('mgmt_fee').value),
    mgmt_is_fixed: $('mgmt_is_fixed').checked,
    mgmt_items: Array.from($('mgmtList').querySelectorAll('.mgmt-row')).map((row) => ({
      name: row.querySelector('input').value.trim(),
      amount: num(row.querySelectorAll('input')[1].value),
    })).filter((entry) => entry.name),
    approval_date: $('approval_date').value.trim(),
    parking: $('parking').value.trim(),
    elevator: $('elevator').value,
    move_in_date: $('move_in_date').value.trim(),
    is_illegal_building: $('is_illegal_building').value,
    options: Array.from(document.querySelectorAll('input[name=option]:checked')).map((box) => box.value),
    feature_summary: $('feature_summary').value.trim(),
    description: $('description').value,
    memo: $('memo').value,
    internal_no: $('internal_no').value.trim(),
    rental_type: $('rental_type').value,
    move_in_immediate: $('move_in_immediate').checked,
    building_name: $('building_name').value.trim(),
    building_location: $('building_location').value.trim(),
    loan_amount: num($('loan_amount').value),
    loan_ratio: $('loan_ratio').value.trim(),
    heating_method: $('heating_method').value,
    heating_fuel: $('heating_fuel').value,
    household_parking: num($('household_parking').value),
    duplex: $('duplex').value,
    building_use: $('building_use').value.trim(),
    show_on_map: $('show_on_map').checked,
    floor_as_tier: $('floor_as_tier').checked,
    public_records: collectRecords(),
  };
  return payload;
}

/* ── 🔍 건축물·토지 조회 (공공데이터포털 건축HUB) ───────── */
function setIfEmpty(el, value) {
  if (!el || value === undefined || value === null || value === '') return false;
  if (String(el.value || '').trim()) return false;
  el.value = String(value);
  return true;
}

function applyLookup(result) {
  const fields = result.fields || {};
  const records = result.records || {};
  let filled = 0;
  ['approval_date', 'total_floors', 'exclusive_area', 'supply_area', 'parking', 'elevator', 'is_illegal_building', 'building_use']
    .forEach((key) => { if (setIfEmpty($(key), fields[key])) filled += 1; });
  if (setIfEmpty($('building_location'), result.jibun)) filled += 1;
  const mainUse = fields.building_use || ((records.building || {}).main_use) || '';
  if (setIfEmpty($('building_use'), mainUse)) filled += 1;
  Object.keys(records).forEach((kind) => {
    const block = document.querySelector('#recordsWrap .rec[data-kind="' + kind + '"]');
    if (!block) return;
    const values = records[kind] || {};
    Object.keys(values).forEach((key) => {
      const input = block.querySelector('input[data-key="' + key + '"]');
      if (setIfEmpty(input, values[key])) filled += 1;
    });
  });
  return filled;
}

async function lookupAddress() {
  const address = $('address').value.trim();
  if (!address) { toast('주소를 먼저 적어 주세요.', true); $('address').focus(); return; }
  const button = $('btnLookup');
  const label = button.textContent;
  button.disabled = true;
  button.textContent = '조회 중…';
  $('lookupInfo').textContent = '건축물대장을 조회하는 중…';
  $('lookupInfo').style.color = '';
  try {
    const result = await api('/api/listings/lookup-address', {
      method: 'POST',
      body: JSON.stringify({address: address, dong: $('dong_name').value.trim(), ho: $('ho_name').value.trim(), dong_ho: joinDongHo($('dong_name').value, $('ho_name').value)})
    });
    const filled = applyLookup(result);
    const parts = [];
    if (result.jibun) parts.push(result.jibun);
    if (result.summary) parts.push(result.summary);
    if (filled) parts.push(filled + '개 칸 채움');
    if (result.warnings && result.warnings.length) parts.push('⚠ ' + result.warnings.join(' / '));
    $('lookupInfo').textContent = parts.join(' · ');
    $('lookupInfo').style.color = '';
    if (result.ok) {
      toast('조회했습니다. ' + (filled ? filled + '개 칸을 채웠습니다.' : '이미 적은 칸은 그대로 두었습니다.'));
    } else {
      toast(result.summary || '건축물대장 자료가 없습니다.', true);
    }
  } catch (error) {
    $('lookupInfo').textContent = '조회 실패: ' + error.message;
    $('lookupInfo').style.color = 'var(--danger)';
    toast('건축물·토지 조회 실패: ' + error.message, true);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

function updateCount(id, value, max) {
  const len = (value || '').length;
  const el = $(id);
  el.textContent = len.toLocaleString() + ' / ' + max.toLocaleString() + '자';
  el.className = 'char-count ' + (len > max ? 'over' : 'ok');
}

function updateDescCount() {
  updateCount('descCount', $('description').value, MAX_DESC);
}

function updateFeatCount() {
  updateCount('featCount', $('feature_summary').value, MAX_FEAT);
}

function updateMemoCount() {
  updateCount('memoCount', $('memo').value, MAX_MEMO);
}

/* ── 사진 ─────────────────────────────────────────── */
function renderPhotos() {
  const box = $('thumbs');
  const parts = [];
  state.photos.forEach((photo) => {
    parts.push('<div class="thumb"><img src="' + esc(photo.url) + '" alt=""><button type="button" data-name="' + esc(photo.name) + '" title="사진 삭제">✕</button></div>');
  });
  state.draft.forEach((file, index) => {
    parts.push('<div class="thumb"><img src="' + file.__url + '" alt=""><button type="button" data-draft="' + index + '" title="선택 취소">✕</button><div class="pending">저장 전</div></div>');
  });
  box.innerHTML = parts.join('');
  box.querySelectorAll('button[data-name]').forEach((btn) => {
    btn.addEventListener('click', () => deletePhoto(btn.dataset.name));
  });
  box.querySelectorAll('button[data-draft]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const index = Number(btn.dataset.draft);
      URL.revokeObjectURL(state.draft[index].__url);
      state.draft.splice(index, 1);
      renderPhotos();
    });
  });
}

async function uploadPhotos(listingId, files) {
  const form = new FormData();
  Array.from(files).forEach((file) => form.append('files', file, file.name));
  const res = await fetch('/api/listings/' + listingId + '/photos', {method: 'POST', body: form});
  let body = null;
  try { body = await res.json(); } catch (e) { body = null; }
  if (!res.ok) {
    const detail = body && body.detail ? body.detail : ('HTTP ' + res.status);
    throw new Error(detail);
  }
  if (body && body.skipped && body.skipped.length) {
    toast('일부 사진을 올리지 못했습니다: ' + body.skipped.map((item) => item.name + ' — ' + item.reason).join(', '), true);
  }
  return body || {};
}

async function deletePhoto(name) {
  if (!state.current) return;
  if (!confirm('이 사진을 삭제할까요?')) return;
  try {
    const res = await api('/api/listings/' + state.current.id + '/photos/' + encodeURIComponent(name), {method: 'DELETE'});
    state.photos = res.photos || [];
    renderPhotos();
    toast('사진을 삭제했습니다.');
    loadList();
  } catch (e) {
    toast('사진 삭제 실패: ' + e.message, true);
  }
}

/* ── 점검 · 저장 ──────────────────────────────────── */
const STATUS_ORDER = {error: 0, warning: 1, info: 2, ok: 3};
function showCheck(result) {
  if (!result || !result.items) return;
  state.check = result;
  $('checkWrap').hidden = false;
  const head = $('checkHead');
  const badge = result.errors ? '<span class="badge b-danger">필수 ' + result.errors + '건 누락</span>'
    : (result.warnings ? '<span class="badge b-warn">확인 ' + result.warnings + '건</span>' : '<span class="badge b-ok">이상 없음</span>');
  head.innerHTML = badge + '<span class="muted" style="font-weight:500">' + esc(result.summary || '') + '</span>';
  const items = result.items.slice().sort((a, b) => (STATUS_ORDER[a.status] || 9) - (STATUS_ORDER[b.status] || 9));
  $('checkList').innerHTML = items.map((item) =>
    '<div class="check-row ' + item.status + '"><span class="dot"></span><div><b>' + esc(item.label) + '</b> · ' + esc(item.message) + '</div></div>'
  ).join('');
  const footer = result.office_footer || '';
  $('officeBox').innerHTML = footer
    ? '<div style="display:flex;gap:8px;align-items:flex-start"><div style="flex:1">' + esc(footer) + '</div>' +
      '<button class="btn mini" id="btnCopyFooter">복사</button></div>'
    : '';
  const copyBtn = $('btnCopyFooter');
  if (copyBtn) copyBtn.addEventListener('click', () => copyText(footer));
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast('복사했습니다.');
  } catch (e) {
    const area = document.createElement('textarea');
    area.value = text;
    document.body.appendChild(area);
    area.select();
    document.execCommand('copy');
    area.remove();
    toast('복사했습니다.');
  }
}

async function save() {
  const payload = collectForm();
  if (payload.description && payload.description.length > MAX_DESC) {
    toast('광고 설명은 1,000자 이내로 줄여 주세요.', true);
    return;
  }
  if (payload.feature_summary && payload.feature_summary.length > MAX_FEAT) {
    toast('매물 특징은 ' + MAX_FEAT + '자 이내로 줄여 주세요.', true);
    $('feature_summary').focus();
    return;
  }
  if (payload.memo && payload.memo.length > MAX_MEMO) {
    toast('비공개 메모는 ' + MAX_MEMO.toLocaleString() + '자 이내로 줄여 주세요.', true);
    $('memo').focus();
    return;
  }
  const btn = $('btnSave');
  btn.disabled = true;
  try {
    let res;
    if (state.current) {
      res = await api('/api/listings/' + state.current.id, {method: 'PUT', body: JSON.stringify(payload)});
    } else {
      res = await api('/api/listings', {method: 'POST', body: JSON.stringify(payload)});
    }
    state.current = res.listing;
    state.photos = res.listing.photos || [];
    $('formTitle').textContent = '매물 수정 · #' + res.listing.id;
    $('formSub').textContent = res.listing.title || '';
    $('btnDelete').hidden = false;
    if (state.draft.length) {
      await uploadPhotos(res.listing.id, state.draft.map((file) => file));
      state.draft.forEach((file) => file.__url && URL.revokeObjectURL(file.__url));
      state.draft = [];
      const fresh = await api('/api/listings/' + res.listing.id);
      state.current = fresh.listing;
      state.photos = fresh.listing.photos || [];
    }
    if (state.draftRecords.length) {
      for (const item of state.draftRecords) {
        const form = new FormData();
        form.append('kind', item.kind);
        form.append('file', item.file, item.file.name);
        await fetch('/api/listings/' + res.listing.id + '/records', {method: 'POST', body: form});
      }
      state.draftRecords = [];
      const fresh = await api('/api/listings/' + res.listing.id);
      state.current = fresh.listing;
      state.documents = fresh.listing.record_documents || {};
      renderRecords(fresh.listing.public_records, state.documents);
    }
    $('photoInput').value = '';
    renderPhotos();
    showCheck(res.check);
    await loadList();
    toast('저장했습니다.');
  } catch (e) {
    toast('저장 실패: ' + e.message, true);
  } finally {
    btn.disabled = false;
  }
}

async function checkDraft() {
  try {
    const result = await api('/api/listings/ad-check', {method: 'POST', body: JSON.stringify(collectForm())});
    showCheck(result);
    $('checkWrap').scrollIntoView({behavior: 'smooth', block: 'nearest'});
  } catch (e) {
    toast('점검 실패: ' + e.message, true);
  }
}

async function deleteListing() {
  if (!state.current) return;
  if (!confirm('매물 #' + state.current.id + ' ‘' + (state.current.title || '') + '’ 을(를) 삭제할까요?\\n사진도 함께 지워집니다.')) return;
  try {
    await api('/api/listings/' + state.current.id, {method: 'DELETE'});
    toast('삭제했습니다.');
    clearForm();
    await loadList();
  } catch (e) {
    toast('삭제 실패: ' + e.message, true);
  }
}

async function selectListing(id) {
  try {
    const data = await api('/api/listings/' + id);
    state.current = data.listing;
    fillForm(data.listing);
    renderList();
    const check = await api('/api/listings/' + id + '/ad-check');
    showCheck(check);
    $('formCard').scrollIntoView({behavior: 'smooth', block: 'start'});
  } catch (e) {
    toast('매물을 불러오지 못했습니다: ' + e.message, true);
  }
}

async function generateAd() {
  const btn = $('btnGen');
  btn.disabled = true;
  btn.textContent = '만드는 중…';
  try {
    const payload = collectForm();
    payload.target = $('genTarget').value;
    if (state.current) payload.listing_id = state.current.id;
    const res = await api('/api/listings/generate-ad', {method: 'POST', body: JSON.stringify(payload)});
    $('description').value = res.text || '';
    updateDescCount();
    const marks = (res.landmarks || []).slice(0, 3).map((item) => item.name + ' ' + item.walk_min + '분').join(' · ');
    const g = res.geo || {};
    const source = g.source === 'nominatim' ? '주소 확인 완료'
      : (g.source && g.source.indexOf('keyword') === 0 ? '주소 키워드로 확인' : '주소 좌표 확인 안 됨');
    $('genInfo').textContent = source + (marks ? ' · ' + marks : '') + ' · ' + (res.length || 0) + '자';
  } catch (e) {
    toast('문구 생성 실패: ' + e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = '✨ 주소 기반 홍보 문구 자동 생성';
  }
}

/* ── 공적장부 4종 ───────────────────────────────── */
const RECORD_KINDS = [
  {kind: 'building', label: '건축물대장', fields: [['main_use','주용도'],['total_floors','총층수'],['approval_date','사용승인일'],['exclusive_area','전용면적'],['common_area','공용면적'],['parking','주차'],['elevator','승강기'],['illegal_building','위반건축물'],['address','소재지'],['note','비고']]},
  {kind: 'registry', label: '등기부등본', fields: [['owner','소유자'],['mortgage','근저당'],['seizure','압류·가압류'],['read_date','열람일'],['address','소재지'],['note','비고']]},
  {kind: 'land', label: '토지대장', fields: [['jimok','지목'],['area','토지면적'],['official_price','공시지가'],['address','소재지'],['note','비고']]},
  {kind: 'land_use', label: '토지이용계획', fields: [['zone','용도지역'],['district','지구·구역'],['note','특이사항']]},
];
function recBlock(kind) {
  return $('recordsWrap').querySelector('.rec[data-kind="' + kind + '"]');
}

function renderRecords(values, documents) {
  const wrap = $('recordsWrap');
  if (!wrap.dataset.built) {
    wrap.innerHTML = RECORD_KINDS.map((cfg) =>
      '<div class="rec" data-kind="' + cfg.kind + '">' +
        '<div class="rec-head"><b>' + cfg.label + '</b><div class="files">' +
          '<label class="btn mini rec-file"><span class="fname">파일 선택</span><input type="file" accept=".pdf,.txt,.md,image/*" hidden></label>' +
          '<button type="button" class="btn mini" data-act="text">텍스트 붙여넣기</button>' +
          '<button type="button" class="btn mini primary" data-act="extract">자동 추출 후 채우기</button>' +
        '</div></div>' +
        '<div class="rec-fields">' + cfg.fields.map((f) =>
          '<label><span>' + f[1] + '</span><input data-key="' + f[0] + '" placeholder=""></label>').join('') + '</div>' +
        '<textarea class="rec-text" rows="3" placeholder="' + cfg.label + ' 페이지의 글자를 그대로 붙여넣으세요"></textarea>' +
        '<div class="rec-docs"></div>' +
      '</div>').join('');
    wrap.dataset.built = '1';
    wrap.querySelectorAll('.rec').forEach((block) => {
      const kind = block.dataset.kind;
      block.querySelector('input[type=file]').addEventListener('change', (event) => {
        block.__file = (event.target.files || [])[0] || null;
        block.querySelector('.fname').textContent = block.__file ? block.__file.name.slice(0, 22) : '파일 선택';
      });
      block.querySelector('[data-act=text]').addEventListener('click', () => block.querySelector('.rec-text').classList.toggle('open'));
      block.querySelector('[data-act=extract]').addEventListener('click', () => extractRecord(kind));
    });
  }
  const rec = values || {};
  RECORD_KINDS.forEach((cfg) => {
    const block = recBlock(cfg.kind);
    const data = rec[cfg.kind] || {};
    block.querySelectorAll('[data-key]').forEach((input) => { input.value = data[input.dataset.key] || ''; });
    const docs = (documents || {})[cfg.kind] || [];
    const pending = state.draftRecords.filter((item) => item.kind === cfg.kind);
    block.querySelector('.rec-docs').innerHTML =
      docs.map((doc) => '<span class="rec-doc"><a href="' + esc(doc.url) + '" target="_blank" rel="noopener">' + esc(doc.name) + '</a>' +
        '<button type="button" data-doc="' + esc(doc.name) + '" title="문서 삭제">✕</button></span>').join('') +
      pending.map((item) => '<span class="rec-doc"><span class="pending">저장 전 · ' + esc(item.file.name) + '</span></span>').join('');
    block.querySelectorAll('[data-doc]').forEach((btn) => {
      btn.addEventListener('click', () => deleteRecordDoc(cfg.kind, btn.dataset.doc));
    });
  });
}

function collectRecords() {
  const out = {};
  RECORD_KINDS.forEach((cfg) => {
    const block = recBlock(cfg.kind);
    const values = {};
    block.querySelectorAll('[data-key]').forEach((input) => { values[input.dataset.key] = input.value.trim(); });
    out[cfg.kind] = values;
  });
  return out;
}

async function extractRecord(kind) {
  const block = recBlock(kind);
  const file = block.__file || null;
  const text = block.querySelector('.rec-text').value.trim();
  const info = $('recInfo');
  if (!file && !text) {
    toast('문서 파일을 고르거나 페이지 텍스트를 붙여넣으세요.', true);
    return;
  }
  const form = new FormData();
  form.append('kind', kind);
  form.append('text', text);
  if (state.current) form.append('listing_id', String(state.current.id));
  if (file) form.append('file', file, file.name);
  info.textContent = '문서를 읽는 중…';
  try {
    const res = await fetch('/api/listings/parse-record', {method: 'POST', body: form});
    let data = {};
    try { data = await res.json(); } catch (e) { data = {}; }
    if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
    const rec = (data.records || {})[kind] || {};
    block.querySelectorAll('[data-key]').forEach((input) => {
      const value = rec[input.dataset.key];
      if (value && !input.value) input.value = value;
    });
    const filled = [];
    Object.entries(data.fields || {}).forEach(([key, value]) => {
      const el = document.getElementById(key);
      if (!el || value === '' || value === null || value === undefined || el.value) return;
      el.value = value;
      filled.push(key);
    });
    if (file && !state.current) state.draftRecords.push({kind: kind, file: file});
    if (state.current) {
      const fresh = await api('/api/listings/' + state.current.id);
      state.current = fresh.listing;
      state.documents = fresh.listing.record_documents || {};
      (data.applied || []).forEach((key) => {
        const el = document.getElementById(key);
        if (el && fresh.listing[key] !== undefined && fresh.listing[key] !== null) el.value = fresh.listing[key];
      });
      renderRecords(fresh.listing.public_records, state.documents);
    } else {
      renderRecords(collectRecords(), state.documents);
    }
    const warns = (data.warnings || []).join(' / ');
    info.textContent = (data.ok ? '추출 완료: ' : '확인 필요: ') + (data.kind_label || '') +
      ' · 문서 글자 ' + (data.text_length || 0).toLocaleString() + '자' + (warns ? ' · ' + warns : '');
    toast(data.ok ? '공적장부에서 ' + filled.length + '개 칸을 채웠습니다.' : '값을 찾지 못했습니다(텍스트를 붙여넣어 보세요).', !data.ok);
  } catch (e) {
    info.textContent = '';
    toast('공적장부 추출 실패: ' + e.message, true);
  }
}

async function deleteRecordDoc(kind, name) {
  if (!state.current) {
    state.draftRecords = state.draftRecords.filter((item) => item.file.name !== name);
    renderRecords(collectRecords(), state.documents);
    return;
  }
  if (!confirm('이 공적장부 문서를 삭제할까요? (요약 값은 남습니다)')) return;
  try {
    const res = await api('/api/listings/' + state.current.id + '/records/' + kind + '/' + encodeURIComponent(name), {method: 'DELETE'});
    state.documents = res.documents || {};
    renderRecords(collectRecords(), state.documents);
    toast('문서를 삭제했습니다.');
  } catch (e) {
    toast('문서 삭제 실패: ' + e.message, true);
  }
}

/* ── 이벤트 ───────────────────────────────────────── */
$('btnNew').addEventListener('click', () => { clearForm(); $('formCard').scrollIntoView({behavior: 'smooth', block: 'start'}); });
$('btnClear').addEventListener('click', clearForm);
$('btnReload').addEventListener('click', loadList);
$('btnSave').addEventListener('click', save);
$('btnCheck').addEventListener('click', checkDraft);
$('btnDelete').addEventListener('click', deleteListing);
$('btnGen').addEventListener('click', generateAd);
$('btnAddMgmt').addEventListener('click', () => addMgmtRow('', null));
$('description').addEventListener('input', updateDescCount);
$('feature_summary').addEventListener('input', updateFeatCount);
$('memo').addEventListener('input', updateMemoCount);
let searchTimer = null;
$('q').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadList, 250); });
$('fTrade').addEventListener('change', loadList);
$('fType').addEventListener('change', loadList);
$('sortBy').addEventListener('change', () => setSort($('sortBy').value));
document.querySelectorAll('#tbl th.sortable').forEach((th) => {
  th.addEventListener('click', () => toggleSort(th.dataset.sort));
});
$('photoInput').addEventListener('change', (event) => {
  const files = Array.from(event.target.files || []);
  if (!files.length) return;
  if (state.current) {
    uploadPhotos(state.current.id, files).then(async () => {
      const fresh = await api('/api/listings/' + state.current.id);
      state.current = fresh.listing;
      state.photos = fresh.listing.photos || [];
      $('photoInput').value = '';
      renderPhotos();
      toast(files.length + '장을 올렸습니다.');
      loadList();
    }).catch((e) => toast('사진 올리기 실패: ' + e.message, true));
    return;
  }
  files.forEach((file) => {
    file.__url = URL.createObjectURL(file);
    state.draft.push(file);
  });
  $('photoInput').value = '';
  renderPhotos();
});
['trade_type'].forEach((id) => $(id).addEventListener('change', () => {
  const trade = $('trade_type').value;
  $('monthly_rent').disabled = trade !== '월세';
  if (trade !== '월세') $('monthly_rent').value = '';
}));

$('btnPw').addEventListener('click', (event) => { event.preventDefault(); openPw(); });
$('btnLookup').addEventListener('click', lookupAddress);
$('address').addEventListener('keydown', (event) => {
  if (event.key === 'Enter') { event.preventDefault(); lookupAddress(); }
});
$('pwClose').addEventListener('click', closePw);
$('pwCancel').addEventListener('click', closePw);
$('pwSave').addEventListener('click', savePw);
$('pwModal').addEventListener('click', (event) => { if (event.target === $('pwModal')) closePw(); });
['pwCurrent', 'pwNew', 'pwNew2'].forEach((id) => {
  $(id).addEventListener('keydown', (event) => { if (event.key === 'Enter') savePw(); });
});
$('btnLogout').addEventListener('click', async (event) => {
  event.preventDefault();
  try { await fetch('/api/listings/auth/logout', {method: 'POST'}); } catch (error) { /* 무시 */ }
  location.href = '/listings';
});

(async function init() {
  renderRecords({}, {});
  await loadList();
  updateDescCount();
  updateFeatCount();
  updateMemoCount();
  try {
    const health = await fetch('/api/health').then((res) => res.json());
    setConn(!!health.ok);
  } catch (e) { setConn(false); }
})();
</script>
</body>
</html>
"""


LOGIN_HTML = r"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#1b2a4a">
<title>매물장 로그인 · 미래부동산</title>
<style>
  :root{
    --line:#e4e9f2; --line-strong:#d3dbe8; --text:#182033; --muted:#6d7b91;
    --primary:#2f6bed; --primary-dark:#1f52c4; --danger:#d93a3f; --ok:#0f9d58; --warn:#c77700;
  }
  *{box-sizing:border-box}
  html,body{margin:0;padding:0}
  body{min-height:100vh;background:linear-gradient(160deg,#16233d,#243a63 58%,#2f6bed);display:grid;place-items:center;
    padding:22px 16px;color:var(--text);font-size:14px;line-height:1.5;
    font-family:"Pretendard","Apple SD Gothic Neo","Malgun Gothic","Noto Sans KR",system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
    -webkit-font-smoothing:antialiased;}
  .card{width:min(400px,100%);background:#fff;border-radius:18px;box-shadow:0 24px 60px rgba(8,16,32,.38);overflow:hidden}
  .head{padding:24px 22px 14px;text-align:center}
  .logo{width:54px;height:54px;border-radius:16px;background:#eef4ff;display:grid;place-items:center;font-size:27px;margin:0 auto 11px}
  h1{font-size:18px;margin:0;font-weight:800;letter-spacing:-.2px}
  .sub{font-size:11.5px;color:var(--muted);margin-top:4px}
  .body{padding:0 22px 20px;display:flex;flex-direction:column;gap:8px}
  label span{display:block;font-size:11.5px;font-weight:700;color:var(--muted);margin-bottom:3px}
  input{width:100%;font-family:inherit;font-size:15px;padding:11px 12px;border:1px solid var(--line-strong);border-radius:10px;outline:none;background:#fff;color:var(--text)}
  input:focus{border-color:var(--primary);box-shadow:0 0 0 3px rgba(47,107,237,.14)}
  .btn{font-family:inherit;font-size:13.5px;font-weight:800;padding:10px 12px;border-radius:10px;border:1px solid var(--line-strong);background:#fff;color:#3c4a60;cursor:pointer}
  .btn:hover{border-color:#b9c5d8}
  .btn.primary{background:var(--primary);border-color:var(--primary);color:#fff;width:100%;padding:12px;font-size:15px;border-radius:11px}
  .btn.primary:hover{background:var(--primary-dark)}
  .btn:disabled{opacity:.6;cursor:default}
  .msg{font-size:12.5px;line-height:1.5;min-height:18px;color:var(--muted);word-break:break-word}
  .msg.bad{color:var(--danger);font-weight:700}
  .msg.ok{color:var(--ok);font-weight:700}
  .link{background:none;border:none;color:var(--primary);font-size:12.5px;font-weight:700;padding:7px 0 2px;cursor:pointer;text-align:center;font-family:inherit}
  .reset{display:none;flex-direction:column;gap:8px;border-top:1px dashed var(--line);margin-top:4px;padding-top:13px}
  .reset.on{display:flex}
  .hint{font-size:11.5px;color:var(--muted);line-height:1.6}
  .ssh{display:none;background:#f6f8fd;border:1px solid #e5ebf8;border-radius:10px;padding:9px 10px;
    font-size:11.5px;color:#3c4a60;white-space:pre-wrap;word-break:break-all;line-height:1.6}
  .ssh.on{display:block}
  .foot{padding:12px 22px 15px;text-align:center;font-size:11px;color:var(--muted);border-top:1px solid var(--line);background:#fbfcff}
  .foot a{color:var(--muted)}
  .foot a:hover{color:var(--primary)}
</style>
</head>
<body>
<div class="card">
  <div class="head">
    <div class="logo">🏢</div>
    <h1>미래부동산 매물장</h1>
    <div class="sub">__OFFICE_NAME__ · __OFFICE_PHONE__</div>
  </div>
  <div class="body">
    <label><span>비밀번호</span></label>
    <input type="password" id="pw" autocomplete="current-password" placeholder="매물장 비밀번호" autofocus>
    <button class="btn primary" id="btnLogin">🔒 열기</button>
    <div class="msg" id="msg"></div>
    <button class="link" id="btnForgot">비밀번호를 잊으셨나요? (텔레그램으로 초기화)</button>
    <div class="reset" id="reset">
      <div class="hint">형원 님의 텔레그램으로 6자리 인증번호를 보냅니다(5분 유효).</div>
      <button class="btn" id="btnSend">📨 인증번호 받기</button>
      <div class="msg" id="resetMsg"></div>
      <label><span>인증번호 (6자리)</span></label>
      <input type="text" id="code" inputmode="numeric" maxlength="6" placeholder="123456" autocomplete="one-time-code">
      <label><span>새 비밀번호 (6자 이상)</span></label>
      <input type="password" id="newPw" autocomplete="new-password">
      <label><span>새 비밀번호 확인</span></label>
      <input type="password" id="newPw2" autocomplete="new-password">
      <button class="btn primary" id="btnReset">비밀번호 재설정</button>
      <div class="ssh" id="ssh"></div>
    </div>
  </div>
  <div class="foot"><a href="/">자동 발신 대시보드</a> · <a href="/apps">앱 다운로드</a></div>
</div>
<script>
const $ = (id) => document.getElementById(id);
function say(el, text, kind) {
  el.className = 'msg' + (kind ? ' ' + kind : '');
  el.textContent = text || '';
}
async function post(path, body) {
  const res = await fetch(path, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body || {})
  });
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (!res.ok) {
    const detail = data && data.detail ? (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)) : ('HTTP ' + res.status);
    throw new Error(detail);
  }
  return data || {};
}
async function login() {
  const password = $('pw').value.trim();
  if (!password) { say($('msg'), '비밀번호를 입력하세요.', 'bad'); $('pw').focus(); return; }
  $('btnLogin').disabled = true;
  say($('msg'), '확인 중…');
  try {
    await post('/api/listings/auth/login', {password});
    say($('msg'), '열었습니다.', 'ok');
    location.replace('/listings');
  } catch (e) {
    say($('msg'), e.message, 'bad');
    $('pw').select();
  } finally {
    $('btnLogin').disabled = false;
  }
}
async function sendCode() {
  $('btnSend').disabled = true;
  say($('resetMsg'), '텔레그램으로 보내는 중…');
  $('ssh').className = 'ssh';
  try {
    const data = await post('/api/listings/auth/reset/request');
    if (data.ok) {
      say($('resetMsg'), data.message || '인증번호를 보냈습니다.', 'ok');
      $('code').focus();
    } else {
      say($('resetMsg'), '텔레그램이 설정되어 있지 않습니다. 아래 방법으로 초기화하세요.', 'bad');
      $('ssh').textContent = data.message || '';
      $('ssh').className = 'ssh on';
    }
  } catch (e) {
    say($('resetMsg'), e.message, 'bad');
  } finally {
    $('btnSend').disabled = false;
  }
}
async function resetPassword() {
  const code = $('code').value.replace(/\D/g, '');
  const next = $('newPw').value.trim();
  const again = $('newPw2').value.trim();
  if (code.length !== 6) { say($('resetMsg'), '인증번호 6자리를 입력하세요.', 'bad'); return; }
  if (next.length < 6) { say($('resetMsg'), '새 비밀번호는 6자 이상이어야 합니다.', 'bad'); return; }
  if (next !== again) { say($('resetMsg'), '새 비밀번호 확인이 서로 다릅니다.', 'bad'); return; }
  $('btnReset').disabled = true;
  try {
    await post('/api/listings/auth/reset/confirm', {code, new_password: next});
    say($('resetMsg'), '비밀번호를 새로 정했습니다. 매물장으로 들어갑니다…', 'ok');
    location.replace('/listings');
  } catch (e) {
    say($('resetMsg'), e.message, 'bad');
  } finally {
    $('btnReset').disabled = false;
  }
}
$('btnLogin').addEventListener('click', login);
$('pw').addEventListener('keydown', (e) => { if (e.key === 'Enter') login(); });
$('btnForgot').addEventListener('click', () => {
  $('reset').classList.toggle('on');
  if ($('reset').classList.contains('on')) $('btnSend').focus();
});
$('btnSend').addEventListener('click', sendCode);
$('btnReset').addEventListener('click', resetPassword);
$('code').addEventListener('input', () => { $('code').value = $('code').value.replace(/\D/g, '').slice(0, 6); });
</script>
</body>
</html>
"""


def login_response() -> HTMLResponse:
    """비밀번호 로그인 화면(잠금 상태에서 `/listings` 로 들어오면 이 화면)."""
    page = LOGIN_HTML
    page = page.replace("__OFFICE_NAME__", OFFICE["name"])
    page = page.replace("__OFFICE_PHONE__", OFFICE["phone"])
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


def response() -> HTMLResponse:
    """매물장 페이지 HTML(한글 UI · 캐시 없음)."""
    page = HTML
    page = page.replace("__OFFICE_NAME__", OFFICE["name"])
    page = page.replace("__OFFICE_PHONE__", OFFICE["phone"])
    page = page.replace("__TRADE_OPTIONS__", _options(TRADE_TYPES, "", "거래 전체"))
    page = page.replace("__TYPE_OPTIONS__", _options(LISTING_TYPES, "", "종류 전체"))
    page = page.replace("__LISTING_TYPES__", _options(LISTING_TYPES, "", "선택"))
    page = page.replace("__TRADE_TYPES__", _options(TRADE_TYPES, "월세", ""))
    page = page.replace("__DIRECTIONS__", _options(DIRECTIONS, "", "선택"))
    page = page.replace("__DIRECTION_BASES__", _options(DIRECTION_BASES, "", "선택"))
    page = page.replace("__ILLEGAL__", _illegal_options())
    page = page.replace("__OPTION_CHIPS__", _option_chips())
    page = page.replace("__DESC_MAX__", str(DESCRIPTION_MAX))
    page = page.replace("__RENTAL_TYPES__", _options(RENTAL_TYPES, "", "선택"))
    page = page.replace("__HEATING_METHODS__", _options(HEATING_METHODS, "", "선택"))
    page = page.replace("__HEATING_FUELS__", _options(HEATING_FUELS, "", "선택"))
    page = page.replace("__DUPLEX_OPTIONS__", _options(DUPLEX_OPTIONS, "", "선택"))
    page = page.replace("__LOAN_RATIO_LIST__", _datalist_options(LOAN_RATIOS))
    page = page.replace("__BUILDING_USE_LIST__", _datalist_options(BUILDING_USES))
    page = page.replace("__FEATURE_MAX__", str(FEATURE_SUMMARY_MAX))
    page = page.replace("__MEMO_MAX__", str(MEMO_MAX))
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})
