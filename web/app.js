"use strict";

// ---------- helpers ----------
const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const hm = (iso) => (iso ? iso.slice(11, 16) : "");
const day = (iso) => new Date(iso).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const todayIndex = () => (new Date().getDay() + 6) % 7; // weeks start on Monday
const mins = (t) => { const [h, m] = t.split(":").map(Number); return h * 60 + m; };
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const inTime = (s) => {
  const m = Math.round(s / 60);
  return m < 60 ? `${m} min` : m < 1440 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${Math.floor(m / 1440)} d`;
};
const streamUrl = () => `/api/camera/stream?t=${Date.now()}`;
const formData = (form) => Object.fromEntries(new FormData(form).entries());
const svg = (path) => `<svg viewBox="0 0 24 24">${path}</svg>`;
const ICON = {
  x: svg('<path d="M18 6 6 18M6 6l12 12"/>'),
  plus: svg('<path d="M12 5v14M5 12h14"/>'),
  back: svg('<path d="m15 18-6-6 6-6"/>'),
  arrow: svg('<path d="M5 12h14M13 6l6 6-6 6"/>'),
  download: svg('<path d="M12 4v12M7 11l5 5 5-5M5 20h14"/>'),
};

async function api(path, opts = {}) {
  const isForm = opts.body instanceof FormData;
  const res = await fetch(path, {
    ...opts,
    headers: opts.body && !isForm ? { "Content-Type": "application/json" } : {},
    body: opts.body && !isForm ? JSON.stringify(opts.body) : opts.body,
  });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const j = await res.json();
      msg = typeof j.detail === "string" ? j.detail : j.detail?.[0]?.msg || msg;
    } catch {}
    throw new Error(msg);
  }
  return res.status === 204 ? null : res.json();
}

let toastTimer;
function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (bad ? " bad" : "");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), bad ? 6000 : 3000);
}

// Removing an <img> does not end its MJPEG stream in WebKit: point it elsewhere first.
function stopStreams(root) {
  root.querySelectorAll('img[src*="/api/camera/stream"]').forEach((img) => { img.src = "data:,"; });
}

let onSheetClose = null;
function openSheet({ title, body, foot = "", wide = false }) {
  const box = $("#modal-box");
  box.className = "sheet" + (wide ? " wide" : "");
  box.innerHTML = `<div class="sheet-head"><h3>${esc(title)}</h3><button class="quiet icon" data-close title="Close">${ICON.x}</button></div>
    <div class="sheet-body">${body}</div>${foot ? `<div class="sheet-foot">${foot}</div>` : ""}`;
  $("#modal").hidden = false;
  box.querySelectorAll("[data-close]").forEach((b) => (b.onclick = closeModal));
  return box;
}
function closeModal() {
  if ($("#modal").hidden) return;
  stopStreams($("#modal-box"));
  $("#modal-box").innerHTML = "";
  $("#modal").hidden = true;
  const after = onSheetClose;
  onSheetClose = null;
  if (after) after();
}
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });

let timers = [];
function every(ms, fn) {
  const page = $("#view").firstElementChild;
  const run = () => { if (page && page.isConnected) fn().catch((e) => console.warn(e)); };
  run();
  timers.push(setInterval(run, ms));
}

async function rerender() { // redraw the page in place, keeping the scroll position
  const y = window.scrollY;
  await router();
  window.scrollTo(0, y);
}

// ---------- router ----------
const pages = { live: livePage, timetable: timetablePage, classes: classesPage, courses: coursesPage, people: peoplePage, camera: cameraPage };

async function router() {
  timers.forEach(clearInterval);
  timers = [];
  onSheetClose = null;
  closeModal();
  const [, page = "live", id] = location.hash.split("/");
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.page === page));
  // Each visit draws into a fresh container: a slower, older draw (e.g. after closing a dialog)
  // then lands in a container that is no longer on screen instead of replacing the page you went to.
  stopStreams($("#view"));
  const view = document.createElement("div");
  $("#view").replaceChildren(view);
  try {
    if (page === "classes" && id) await classPage(view, id);
    else if (page === "courses" && id) await coursePage(view, id);
    else await (pages[page] || livePage)(view);
  } catch (e) {
    if (view.isConnected) view.innerHTML = `<div class="panel empty"><b>Something went wrong</b>${esc(e.message)}</div>`;
  }
}
window.addEventListener("hashchange", router);
router();

// ---------- Live ----------
async function livePage(view) {
  view.innerHTML = `
    <header class="bar"><h1>Live</h1><div class="tools"><span class="status" id="cam"></span></div></header>
    <div class="live-grid">
      <div class="stage"><img src="${streamUrl()}" alt=""></div>
      <section class="panel pad" id="panel"><span class="faint">Loading…</span></section>
    </div>`;
  every(2500, async () => {
    const c = await api("/api/camera");
    $("#cam").innerHTML = c.error
      ? `<span class="dot bad"></span><span class="err">${esc(c.error.split(". ")[0])}</span>`
      : `<span class="dot ${c.running ? "ok" : ""}"></span>${esc(c.source_label)}`;
  });
  let shown;
  every(1500, async () => {
    const now = await api("/api/schedule/now");
    if (!now.class) {
      shown = null;
      return idle(now);
    }
    const v = await api(`/api/classes/${now.class.id}`);
    if (shown !== v.class.id) {
      shown = v.class.id;
      running(v);
    }
    fill(v);
  });

  function idle(now) {
    const panel = $("#panel");
    if (!panel) return;
    if (now.choose_room) {
      panel.innerHTML = `<div class="now"><div class="eyebrow">No room chosen</div><h3>Which room is this camera in?</h3>
        <p class="muted" style="margin:6px 0 16px">Several rooms have classes right now.</p></div>
        <a class="btn primary" href="#/camera">Choose room</a>`;
      return;
    }
    const n = now.next;
    panel.innerHTML = `<div class="now"><div class="eyebrow">${now.camera_room ? `Room ${esc(now.camera_room)}` : "Any room"}</div><h3>No class now</h3></div>
      ${n ? `<div class="next"><div class="faint">Next · in ${inTime((Date.parse(n.starts_at) - Date.now()) / 1000)}</div>
        <div class="title">${esc(n.course.code)} ${esc(n.course.title)}</div>
        <div class="meta">${n.day} ${n.start}–${n.end}${n.room && !now.camera_room ? ` · ${esc(n.room)}` : ""}</div></div>`
        : `<p class="muted">Nothing in the timetable${now.camera_room ? " for this room" : ""}.</p>`}`;
  }

  function running(v) {
    $("#panel").innerHTML = `
      <div class="now"><div class="eyebrow"><span class="dot live"></span>Live${v.class.room ? ` · Room ${esc(v.class.room)}` : ""}</div>
        <h3 id="lv-title"></h3><div class="meta" id="lv-time"></div><div class="progress"><i id="lv-bar"></i></div></div>
      <div class="count" id="lv-count"></div>
      <ul class="plist" id="lv-list"></ul>
      <a class="link" href="#/classes/${v.class.id}">Open class ${ICON.arrow}</a>`;
  }

  function fill(v) {
    const C = v.class;
    if (!$("#lv-title")) return;
    $("#lv-title").textContent = `${C.course.code} ${C.course.title}`;
    $("#lv-time").textContent = `${hm(C.starts_at)} – ${hm(C.ends_at)}`;
    $("#lv-bar").style.width = `${Math.min(100, (100 * C.elapsed_s) / Math.max(1, C.duration_s))}%`;
    $("#lv-count").innerHTML = `<b>${C.counts.present}</b>of ${C.counts.enrolled} present`;
    $("#lv-list").innerHTML = v.rows.map((r) => `
      <li><span class="dot ${r.status === "present" ? "ok" : r.status === "excused" ? "blue" : ""}"></span>
        <span class="${r.status === "present" || r.override ? "" : "muted"}">${esc(r.name)}</span>
        <span class="time">${r.seen_at ? hm(r.seen_at) : r.override ? esc(r.status_label.replace(" (corrected)", "")) : ""}</span></li>`).join("")
      || `<li class="muted">Nobody in this course yet</li>`;
  }
}

// ---------- Timetable ----------
let ttRoom = null; // room shown on the Timetable page (null = the camera's room)

function weekView(list) {
  if (!list.length) return `<div class="panel empty"><b>No classes in this room</b>Add one, or import the timetable.</div>`;
  const days = list.some((s) => s.weekday === 6) ? 7 : list.some((s) => s.weekday === 5) ? 6 : 5; // weekend only if used
  const from = Math.floor(Math.min(8 * 60, ...list.map((s) => mins(s.start))) / 60) * 60;
  const to = Math.ceil(Math.max(18 * 60, ...list.map((s) => mins(s.end))) / 60) * 60;
  const px = 0.9; // per minute
  const hours = [];
  for (let h = from / 60; h <= to / 60; h++) hours.push(`<span style="top:${(h * 60 - from) * px}px">${String(h).padStart(2, "0")}:00</span>`);
  const nowMin = new Date().getHours() * 60 + new Date().getMinutes();
  const cols = SHORT.slice(0, days).map((_, d) => `<div class="daycol">${list.filter((s) => s.weekday === d).map((s) => {
    const top = (mins(s.start) - from) * px, height = (mins(s.end) - mins(s.start)) * px - 3;
    return `<div class="ev ${s.now ? "now" : ""}" data-id="${s.id}" style="top:${top}px;height:${height}px" title="${esc(`${s.course.code} ${s.course.title}\n${s.start}–${s.end}${s.groups ? `\n${s.groups}` : ""}`)}">
      <b>${esc(s.course.code)}</b><span>${esc(s.course.title)}</span>${height > 70 && s.groups ? `<span>${esc(s.groups)}</span>` : ""}</div>`;
  }).join("")}${d === todayIndex() && nowMin >= from && nowMin <= to ? `<div class="nowline" style="top:${(nowMin - from) * px}px"></div>` : ""}</div>`).join("");
  return `<div class="panel week">
    <div class="week-head" style="--days:${days}"><div></div>${SHORT.slice(0, days).map((d, i) => `<div class="${i === todayIndex() ? "today" : ""}">${d}</div>`).join("")}</div>
    <div class="week-body" style="--days:${days};--hour:${60 * px}px;height:${(to - from) * px + 14}px"><div class="hours">${hours.join("")}</div>${cols}</div>
  </div>`;
}

function dayList(list) {
  if (!list.length) return `<div class="panel empty"><b>No classes yet</b>Add one, or import your school's timetable.</div>`;
  return `<div class="panel">${DAYS.map((d, i) => {
    const today = list.filter((s) => s.weekday === i);
    return today.length ? `<div class="day-label">${d}</div>` + today.map((s) => `
      <div class="row click slot-row" data-id="${s.id}">
        <span class="when">${s.start}–${s.end}</span>
        <div class="grow"><div class="title"><span class="code">${esc(s.course.code)}</span> <span class="tx">${esc(s.course.title)}</span></div></div>
        <span class="meta">${esc(s.groups)}</span>
        <span class="meta" style="width:110px;text-align:right">${esc(s.room)}</span>
      </div>`).join("") : "";
  }).join("")}</div>`;
}

const slotBody = (f) => ({ course_id: +f.course_id, room: f.room, weekday: +f.weekday, start: f.start, end: f.end });

function slotSheet(courses, rooms, s = null, room = "") {
  openSheet({
    title: s ? `${s.course.code} ${s.course.title}` : "Add class time",
    body: `<form id="slot-form">
      ${s?.groups ? `<p class="muted" style="margin-bottom:14px">${esc(s.groups)}</p>` : ""}
      <div style="display:flex;flex-direction:column;gap:12px">
        <label class="field">Course<select name="course_id" required>${courses.map((c) => `<option value="${c.id}" ${c.id === s?.course.id ? "selected" : ""}>${esc(c.code)} · ${esc(c.title)}</option>`).join("")}</select></label>
        <div class="grid2">
          <label class="field">Day<select name="weekday">${DAYS.map((d, i) => `<option value="${i}" ${i === (s?.weekday ?? todayIndex()) ? "selected" : ""}>${d}</option>`).join("")}</select></label>
          <label class="field">Room<input name="room" list="room-list" value="${esc(s?.room ?? room)}" placeholder="e.g. UCA214"></label>
        </div>
        <div class="grid2">
          <label class="field">Starts<input type="time" name="start" value="${s?.start ?? ""}" required></label>
          <label class="field">Ends<input type="time" name="end" value="${s?.end ?? ""}" required></label>
        </div>
      </div>
      <datalist id="room-list">${rooms.map((r) => `<option value="${esc(r)}">`).join("")}</datalist>
    </form>`,
    foot: `${s ? `<button class="quiet danger" id="slot-del">Delete</button>` : ""}<span class="spacer"></span>
      <button data-close>Cancel</button><button class="primary" id="slot-save">${s ? "Save" : "Add"}</button>`,
  });
  $("#slot-save").onclick = async () => {
    const f = $("#slot-form");
    if (!f.reportValidity()) return;
    try {
      await api(s ? `/api/timetable/${s.id}` : "/api/timetable", { method: s ? "PATCH" : "POST", body: slotBody(formData(f)) });
      closeModal();
      rerender();
    } catch (err) { toast(err.message, true); }
  };
  if (s) $("#slot-del").onclick = async () => {
    if (!confirm("Delete this class time?")) return;
    await api(`/api/timetable/${s.id}`, { method: "DELETE" });
    closeModal();
    rerender();
  };
}

function importSheet(school) {
  openSheet({
    title: "Import from EduPage",
    body: `<p class="muted">Courses and class times from the school's current timetable. Importing again replaces the earlier import; class times you added stay.</p>
      <label class="field">School<input id="school" value="${esc(school)}" placeholder="newuu.edupage.org"></label>
      <div id="import-result" hidden class="result"></div>`,
    foot: `<span class="spacer"></span><button data-close>Close</button><button class="primary" id="import-go">Import</button>`,
  });
  $("#import-go").onclick = async () => {
    const btn = $("#import-go");
    btn.disabled = true;
    btn.textContent = "Importing…";
    try {
      const r = await api("/api/import/edupage", { method: "POST", body: { school: $("#school").value } });
      $("#import-result").hidden = false;
      $("#import-result").innerHTML = `<b>${esc(r.timetable)}</b><br>${plural(r.classes, "class time", "class times")} in ${plural(r.rooms.length, "room", "rooms")},
        ${plural(r.courses_added, "new course", "new courses")}${r.courses_updated ? `, ${r.courses_updated} renamed` : ""}.
        ${r.discarded.length ? `<details><summary>${r.discarded.length} discarded</summary><ul>${r.discarded.map((d) => `<li>${esc(d.class)}: ${esc(d.reason)}</li>`).join("")}</ul></details>` : ""}`;
      onSheetClose = rerender;
      btn.textContent = "Done";
    } catch (err) {
      $("#import-result").hidden = false;
      $("#import-result").innerHTML = `<span class="err">${esc(err.message)}</span>`;
      btn.disabled = false;
      btn.textContent = "Import";
    }
  };
}

async function timetablePage(view) {
  const [slots, courses, rooms, cam, school] = await Promise.all([
    api("/api/timetable"), api("/api/courses"), api("/api/rooms"), api("/api/settings/camera-room"), api("/api/import/edupage")]);
  const room = ttRoom ?? cam.room ?? "";
  view.innerHTML = `
    <header class="bar"><h1>Timetable</h1>
      <div class="tools">
        <select id="room">${["", ...rooms].map((r) => `<option value="${esc(r)}" ${r === room ? "selected" : ""}>${r ? `${esc(r)}${r === cam.room ? " (camera)" : ""}` : "All rooms"}</option>`).join("")}</select>
        <button id="import">${ICON.download} Import</button>
        <button class="primary" id="add" ${courses.length ? "" : "disabled"}>${ICON.plus} Add</button>
      </div>
    </header>
    <div id="tt"></div>`;
  const draw = (r) => {
    const list = slots.filter((s) => !r || s.room === r);
    $("#tt").innerHTML = r ? weekView(list) : dayList(list);
    $("#tt").querySelectorAll("[data-id]").forEach((el) => (el.onclick = () => slotSheet(courses, rooms, slots.find((s) => s.id === +el.dataset.id))));
  };
  draw(room);
  $("#room").onchange = (e) => { ttRoom = e.target.value; draw(ttRoom); };
  $("#import").onclick = () => importSheet(school.school);
  $("#add").onclick = () => slotSheet(courses, rooms, null, $("#room").value);
}

// ---------- Classes ----------
async function classesPage(view) {
  const list = await api("/api/classes");
  view.innerHTML = `<header class="bar"><h1>Classes</h1></header>` + (list.length ? `
    <div class="panel"><table>
      <thead><tr><th>Date</th><th>Course</th><th>Room</th><th style="text-align:right">Present</th></tr></thead>
      <tbody>${list.map((c) => `
        <tr class="click" data-id="${c.id}">
          <td style="white-space:nowrap">${c.status === "live" ? '<span class="dot live" style="margin-right:8px"></span>' : ""}${day(c.starts_at)} <span class="faint">${hm(c.starts_at)}</span></td>
          <td><span class="code">${esc(c.course.code)}</span> ${esc(c.course.title)}</td>
          <td class="muted">${esc(c.room) || "–"}</td>
          <td class="num" style="text-align:right">${c.counts.present}<span class="faint"> / ${c.counts.enrolled}</span></td>
        </tr>`).join("")}</tbody>
    </table></div>` : `<div class="panel empty"><b>No classes yet</b>They appear here when the timetable starts them.</div>`);
  view.querySelectorAll("tr[data-id]").forEach((tr) => (tr.onclick = () => (location.hash = `#/classes/${tr.dataset.id}`)));
}

async function classPage(view, id) {
  const render = async () => {
    const v = await api(`/api/classes/${id}`);
    const C = v.class, c = C.counts, live = C.status === "live";
    view.innerHTML = `
      <a class="back" href="#/classes">${ICON.back}Classes</a>
      <header class="bar">
        <div><h1>${esc(C.course.code)} ${esc(C.course.title)}</h1>
          <div class="sub">${live ? '<span class="dot live"></span>Live · ' : ""}${day(C.starts_at)}, ${hm(C.starts_at)}–${hm(C.ended_at || C.ends_at)}${C.room ? ` · ${esc(C.room)}` : ""}</div></div>
        <div class="tools">
          <a class="btn" href="/api/classes/${C.id}/export.csv">${ICON.download} CSV</a>
          ${live ? '<button class="danger" id="end">End now</button>' : '<button class="quiet danger" id="del">Delete</button>'}
        </div>
      </header>
      <div class="count" style="border:0;margin-bottom:12px"><b>${c.present}</b>of ${c.enrolled} present${c.excused ? ` · ${c.excused} excused` : ""}</div>
      <div class="panel">${v.rows.map((r) => `
        <div class="row" data-pid="${r.person_id}">
          <span class="dot ${r.status === "present" ? "ok" : r.status === "excused" ? "blue" : live ? "" : "bad"}"></span>
          <div class="grow"><div class="title ${r.status === "present" || r.status === "excused" ? "" : "muted"}">${esc(r.name)}</div></div>
          <span class="meta num">${r.seen_at ? hm(r.seen_at) : ""}</span>
          <select class="fix" title="Correct">
            <option value="">${esc(r.override ? "Undo correction" : r.status_label)}</option>
            ${["present", "absent", "excused"].map((st) => `<option value="${st}" ${r.override?.status === st ? "selected" : ""}>${st[0].toUpperCase() + st.slice(1)}${r.override?.status === st ? "" : ""}</option>`).join("")}
          </select>
        </div>`).join("") || `<div class="empty"><b>Nobody in this course</b>Add people on the course's page.</div>`}</div>`;
    view.querySelectorAll(".row[data-pid]").forEach((row) => {
      $(".fix", row).onchange = async (e) => {
        await api(`/api/classes/${id}/attendance/${row.dataset.pid}`, { method: "PUT", body: { status: e.target.value || null, note: "" } });
        render();
      };
    });
    if ($("#end")) $("#end").onclick = async () => {
      if (!confirm("End this class now, before its scheduled end?")) return;
      await api(`/api/classes/${id}/end`, { method: "POST" });
      render();
    };
    if ($("#del")) $("#del").onclick = async () => {
      if (!confirm("Delete this class and its attendance?")) return;
      await api(`/api/classes/${id}`, { method: "DELETE" });
      location.hash = "#/classes";
    };
    return live;
  };
  if (await render()) timers.push(setInterval(() => render().catch(() => {}), 3000));
}

// ---------- Courses ----------
let courseQuery = "";

function courseSheet(c = null) {
  openSheet({
    title: c ? "Edit course" : "New course",
    body: `<form id="course-form" class="grid2" style="grid-template-columns:140px 1fr">
      <label class="field">Code<input name="code" required value="${esc(c?.code ?? "")}" placeholder="SE-301"></label>
      <label class="field">Title<input name="title" required value="${esc(c?.title ?? "")}" placeholder="Software Design"></label>
    </form>`,
    foot: `<span class="spacer"></span><button data-close>Cancel</button><button class="primary" id="course-save">${c ? "Save" : "Create"}</button>`,
  });
  $("#course-save").onclick = async () => {
    const f = $("#course-form");
    if (!f.reportValidity()) return;
    try {
      const saved = await api(c ? `/api/courses/${c.id}` : "/api/courses", { method: c ? "PATCH" : "POST", body: formData(f) });
      closeModal();
      if (c) rerender(); else location.hash = `#/courses/${saved.id}`;
    } catch (err) { toast(err.message, true); }
  };
}

async function coursesPage(view) {
  const courses = await api("/api/courses");
  view.innerHTML = `
    <header class="bar"><h1>Courses</h1>
      <div class="tools"><input type="search" id="q" placeholder="Search" value="${esc(courseQuery)}">
        <button class="primary" id="new">${ICON.plus} New course</button></div>
    </header>
    ${courses.length ? `<div class="panel" id="list">${courses.map((c) => `
      <a class="row" href="#/courses/${c.id}" data-q="${esc(`${c.code} ${c.title}`.toLowerCase())}">
        <div class="grow"><div class="title"><span class="code">${esc(c.code)}</span> <span class="tx">${esc(c.title)}</span></div></div>
        <span class="meta">${plural(c.people.length, "person", "people")} · ${c.slots.length}× a week</span>
      </a>`).join("")}</div><div class="panel empty" id="none" hidden><b>No matching courses</b></div>`
      : `<div class="panel empty"><b>No courses yet</b>Create one, or import them on the Timetable page.</div>`}`;
  const filter = () => {
    const q = courseQuery.trim().toLowerCase();
    let shown = 0;
    view.querySelectorAll("#list .row").forEach((r) => { r.hidden = !!q && !r.dataset.q.includes(q); shown += !r.hidden; });
    if ($("#none")) $("#none").hidden = shown > 0 || !courses.length;
  };
  $("#q").oninput = (e) => { courseQuery = e.target.value; filter(); };
  filter();
  $("#new").onclick = () => courseSheet();
}

async function coursePage(view, id) {
  const [courses, people] = await Promise.all([api("/api/courses"), api("/api/people")]);
  const c = courses.find((x) => x.id === +id);
  if (!c) { view.innerHTML = `<a class="back" href="#/courses">${ICON.back}Courses</a><div class="panel empty"><b>Course not found</b></div>`; return; }
  const members = new Set(c.people.map((p) => p.id));
  const others = people.filter((p) => !members.has(p.id));
  view.innerHTML = `
    <a class="back" href="#/courses">${ICON.back}Courses</a>
    <header class="bar"><div><h1>${esc(c.code)} ${esc(c.title)}</h1></div>
      <div class="tools"><button id="edit">Edit</button><button class="quiet danger" id="del">Delete</button></div></header>
    <div class="cols2">
      <section><h2>People · ${c.people.length}</h2><div class="panel">
        ${c.people.map((p) => `<div class="row" data-pid="${p.id}">
          ${p.pictures.length ? `<img class="avatar" src="/api/faces/${p.pictures[0]}.jpg" alt="">` : '<span class="avatar"></span>'}
          <div class="grow"><div class="title">${esc(p.display)}</div></div>
          <button class="quiet icon x" data-remove title="Remove from course">${ICON.x}</button></div>`).join("")
          || '<div class="empty" style="padding:28px">Nobody yet</div>'}
        ${others.length ? `<form class="add-row" id="add"><select name="person_id">${others.map((p) => `<option value="${p.id}">${esc(p.display)}</option>`).join("")}</select>
          <button>${ICON.plus} Add</button></form>` : ""}
      </div></section>
      <section style="margin-top:0"><h2>Class times · ${c.slots.length}</h2><div class="panel">
        ${c.slots.map((s) => `<div class="row slot-row"><span class="when">${SHORT[s.weekday]} ${s.start}–${s.end}</span>
          <div class="grow"><div class="meta">${esc(s.groups) || "&nbsp;"}</div></div><span class="meta">${esc(s.room)}</span></div>`).join("")
          || '<div class="empty" style="padding:28px">Not in the timetable</div>'}
      </div></section>
    </div>`;
  view.querySelectorAll(".row[data-pid]").forEach((row) => {
    $("[data-remove]", row).onclick = async () => {
      await api(`/api/courses/${c.id}/people/${row.dataset.pid}`, { method: "DELETE" });
      rerender();
    };
  });
  if ($("#add")) $("#add").onsubmit = async (e) => {
    e.preventDefault();
    await api(`/api/courses/${c.id}/people`, { method: "POST", body: { person_id: +formData(e.target).person_id } });
    rerender();
  };
  $("#edit").onclick = () => courseSheet(c);
  $("#del").onclick = async () => {
    if (!confirm(`Delete ${c.code}, its class times and its classes?`)) return;
    try {
      await api(`/api/courses/${c.id}`, { method: "DELETE" });
      location.hash = "#/courses";
    } catch (err) { toast(err.message, true); }
  };
}

// ---------- People ----------
const faceTile = (p) => `<div class="face-tile" data-id="${p.id}">
  ${p.pictures.length ? `<img src="/api/faces/${p.pictures[0]}.jpg" alt="" loading="lazy">` : '<div class="ph"></div>'}
  <div class="nm ${p.named ? "" : "unnamed"}">${esc(p.display)}</div></div>`;

async function peoplePage(view) {
  const [people, auto] = await Promise.all([api("/api/people"), api("/api/settings/auto-save")]);
  const unnamed = people.filter((p) => !p.named), named = people.filter((p) => p.named);
  view.innerHTML = `
    <header class="bar"><h1>People</h1>
      <div class="tools"><label class="switch" title="Faces the camera does not know are saved here to name later"><input type="checkbox" id="auto" ${auto.enabled ? "checked" : ""}>Save new faces</label>
        <button class="primary" id="add">${ICON.plus} Add person</button></div>
    </header>
    ${!people.length ? `<div class="panel empty"><b>No one yet</b>${auto.enabled ? "Faces the camera sees are saved here automatically." : "Add people with the button above."}</div>` : ""}
    ${unnamed.length ? `<section><h2>To name · ${unnamed.length}</h2><div class="faces-grid">${unnamed.map(faceTile).join("")}</div></section>` : ""}
    ${named.length ? `<section><h2>${unnamed.length ? `Named · ${named.length}` : plural(named.length, "person", "people")}</h2><div class="faces-grid">${named.map(faceTile).join("")}</div></section>` : ""}`;
  $("#auto").onchange = async (e) => {
    await api("/api/settings/auto-save", { method: "PUT", body: { enabled: e.target.checked } });
    toast(e.target.checked ? "New faces will be saved" : "New faces are not saved");
  };
  $("#add").onclick = () => newPersonSheet();
  view.querySelectorAll(".face-tile").forEach((t) => (t.onclick = () => personSheet(people.find((p) => p.id === +t.dataset.id), people)));

  const sig = people.map((p) => `${p.id}:${p.faces}:${p.display}`).join(",");
  every(4000, async () => { // show newly saved faces while nothing is open
    if (!$("#modal").hidden) return;
    const now = await api("/api/people");
    if (now.map((p) => `${p.id}:${p.faces}:${p.display}`).join(",") !== sig) rerender();
  });
}

function newPersonSheet() {
  openSheet({
    title: "Add person",
    body: `<form id="person-form"><label class="field">Name<input name="name" required placeholder="Full name" autofocus></label></form>`,
    foot: `<span class="spacer"></span><button data-close>Cancel</button><button class="primary" id="person-go">Next</button>`,
  });
  const go = async () => {
    const f = $("#person-form");
    if (!f.reportValidity()) return;
    try {
      const p = await api("/api/people", { method: "POST", body: { name: formData(f).name } });
      enrolSheet(p);
    } catch (err) { toast(err.message, true); }
  };
  $("#person-go").onclick = go;
  $("#person-form").onsubmit = (e) => { e.preventDefault(); go(); };
}

function personSheet(p, everyone) {
  const others = everyone.filter((o) => o.id !== p.id);
  openSheet({
    title: p.display,
    wide: true,
    body: `
      <form id="name-form" style="display:flex;gap:8px"><input name="name" value="${esc(p.name)}" placeholder="Name" style="flex:1"><button class="primary">Save name</button></form>
      ${p.pictures.length ? `<div class="pics">${p.pictures.map((f) => `<div class="pic"><img src="/api/faces/${f}.jpg" alt=""><button type="button" data-face="${f}" title="Remove picture">${ICON.x}</button></div>`).join("")}</div>` : ""}
      <div class="muted" style="font-size:13px">${plural(p.faces, "face sample", "face samples")} · ${p.auto ? "saved automatically" : "added"} ${day(p.created_at)}</div>`,
    foot: `<button class="quiet danger" id="p-del">Delete</button>
      ${others.length ? `<select id="merge" style="max-width:220px"><option value="">Same person as…</option>${others.map((o) => `<option value="${o.id}">${esc(o.display)}</option>`).join("")}</select>` : ""}
      <span class="spacer"></span><button id="p-face">Add face</button>`,
  });
  onSheetClose = rerender;
  $("#name-form").onsubmit = async (e) => {
    e.preventDefault();
    await api(`/api/people/${p.id}`, { method: "PATCH", body: { name: formData(e.target).name } });
    toast("Saved");
    closeModal();
  };
  document.querySelectorAll("#modal-box [data-face]").forEach((b) => (b.onclick = async () => {
    await api(`/api/faces/${b.dataset.face}`, { method: "DELETE" });
    b.closest(".pic").remove();
  }));
  if ($("#merge")) $("#merge").onchange = async (e) => {
    const target = others.find((o) => o.id === +e.target.value);
    if (!target) return;
    if (!confirm(`Merge ${p.display} into ${target.display}? Their pictures and attendance move to ${target.display}.`)) { e.target.value = ""; return; }
    await api(`/api/people/${p.id}/merge`, { method: "POST", body: { into_id: target.id } });
    toast(`Merged into ${target.display}`);
    closeModal();
  };
  $("#p-face").onclick = () => enrolSheet(p);
  $("#p-del").onclick = async () => {
    if (!confirm(`Delete ${p.display}, their pictures and attendance?`)) return;
    await api(`/api/people/${p.id}`, { method: "DELETE" });
    closeModal();
  };
}

function enrolSheet(person) {
  openSheet({
    title: `Take face · ${person.display}`,
    wide: true,
    body: `<div class="stage"><img src="${streamUrl()}" alt=""></div>
      <p class="muted" id="enrol-msg">Look at the camera, alone in the picture, and turn your head a little.</p>`,
    foot: `<span class="spacer"></span><button data-close>Done</button><button class="primary" id="enrol-go">Capture</button>`,
  });
  onSheetClose = rerender;
  $("#enrol-go").onclick = async () => {
    const btn = $("#enrol-go"), msg = $("#enrol-msg");
    btn.disabled = true;
    btn.textContent = "Capturing…";
    try {
      const r = await api(`/api/people/${person.id}/enrol`, { method: "POST" });
      msg.innerHTML = `<b style="color:var(--text)">Saved ${r.saved} samples.</b> Capture again from another angle, or press Done.`;
    } catch (err) {
      msg.innerHTML = `<span class="err">${esc(err.message)}</span>`;
    }
    btn.disabled = false;
    btn.textContent = "Capture";
  };
}

// ---------- Camera ----------
async function cameraPage(view) {
  view.innerHTML = `
    <header class="bar"><h1>Camera</h1></header>
    <div class="panel">
      <div class="row"><span class="dot" id="cam-dot"></span><div class="grow"><div class="title" id="cam-name">…</div><div class="meta" id="cam-meta"></div></div>
        <button id="find">Change</button></div>
      <div class="row"><div class="grow"><div class="title">Room</div><div class="meta">Only this room's classes start</div></div>
        <select id="room" style="min-width:180px"><option value="">Any room</option></select></div>
    </div>
    <section id="picker" hidden>
      <h2>Cameras</h2>
      <div class="cams" id="found"></div>
      <form id="url" style="display:flex;gap:8px;margin-top:14px"><input name="source" placeholder="Or a stream address, e.g. http://192.168.1.5:8080/video" style="flex:1"><button>Use</button></form>
    </section>
    <details class="help section"><summary>Using an iPhone as the camera</summary><ol>
      <li>Same Apple Account on the iPhone and the Mac, Wi‑Fi and Bluetooth on, or connect them with a cable.</li>
      <li>On the iPhone: Settings › General › AirPlay & Continuity › Continuity Camera.</li>
      <li>Stand the iPhone near the Mac, screen locked, in landscape, back camera facing the room.</li>
      <li>Press Change and pick the iPhone. To stop it for a moment, tap Pause on the phone, not Disconnect.</li>
    </ol></details>`;
  Promise.all([api("/api/rooms"), api("/api/settings/camera-room")]).then(([rooms, cam]) => {
    const sel = $("#room");
    if (!sel) return;
    sel.innerHTML = `<option value="">Any room</option>` + rooms.map((r) => `<option value="${esc(r)}" ${r === cam.room ? "selected" : ""}>${esc(r)}</option>`).join("");
    sel.onchange = async (e) => {
      try {
        await api("/api/settings/camera-room", { method: "PUT", body: { room: e.target.value } });
        ttRoom = null;
        toast(e.target.value ? `Camera room: ${e.target.value}` : "Any room");
      } catch (err) { toast(err.message, true); }
    };
  });
  every(2000, async () => {
    const c = await api("/api/camera");
    $("#cam-name").textContent = c.source_label;
    $("#cam-dot").className = `dot ${c.error ? "bad" : c.running ? "ok" : ""}`;
    $("#cam-meta").innerHTML = c.error ? `<span class="err">${esc(c.error)}</span>` : c.running ? `${c.size ? c.size.join(" × ") : ""} · ${c.camera_fps} fps` : "Off · turns on when needed";
  });
  const use = async (source, label = null) => {
    try {
      await api("/api/camera", { method: "PUT", body: { source: String(source), label } });
      toast(`Using ${label || source}`);
      $("#picker").hidden = true;
    } catch (err) { toast(err.message, true); }
  };
  $("#find").onclick = async () => {
    const btn = $("#find");
    btn.disabled = true;
    btn.textContent = "Looking…";
    $("#picker").hidden = false;
    $("#found").innerHTML = `<div class="faint">Looking for cameras…</div>`;
    try {
      const cams = await api("/api/cameras");
      $("#found").innerHTML = cams.map((c, i) => `
        <div class="panel cam ${c.active ? "active" : ""}" data-i="${i}">
          ${c.snapshot ? `<img src="${c.snapshot}" alt="">` : '<div class="ph"></div>'}
          <div class="row"><div class="grow"><div class="title">${esc(c.name)}</div><div class="meta">${c.active ? "In use" : esc(c.kind)}</div></div></div>
        </div>`).join("") || `<div class="muted">No cameras found. Check camera access in System Settings › Privacy & Security › Camera.</div>`;
      $("#found").querySelectorAll(".cam").forEach((el) => (el.onclick = () => { const c = cams[+el.dataset.i]; if (!c.active) use(c.source, c.name); }));
    } catch (err) { $("#found").innerHTML = `<div class="err">${esc(err.message)}</div>`; }
    btn.disabled = false;
    btn.textContent = "Change";
  };
  $("#url").onsubmit = (e) => { e.preventDefault(); const s = formData(e.target).source.trim(); if (s) use(s); };
}
