"use strict";

// ---------- helpers ----------
const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const hm = (iso) => (iso ? iso.slice(11, 16) : "–");
const hms = (iso) => (iso ? iso.slice(11, 19) : "–");
const mmss = (s) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
const day = (iso) => new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
const streamUrl = () => `/api/camera/stream?t=${Date.now()}`;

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
  toastTimer = setTimeout(() => (t.hidden = true), bad ? 6000 : 3500);
}

// Removing an <img> does not end its MJPEG stream in WebKit: point it elsewhere first.
function stopStreams(root) {
  root.querySelectorAll('img[src*="/api/camera/stream"]').forEach((img) => { img.src = "data:,"; });
}

function openModal(html) {
  $("#modal-box").innerHTML = html;
  $("#modal").hidden = false;
}
function closeModal() {
  stopStreams($("#modal-box"));
  $("#modal-box").innerHTML = "";
  $("#modal").hidden = true;
}
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });

let timers = [];
function every(ms, fn) {
  const run = () => fn().catch((e) => console.warn(e));
  run();
  timers.push(setInterval(run, ms));
}

const formData = (form) => Object.fromEntries(new FormData(form).entries());

const STATUS_CHIP = { present: "green", absent: "red", excused: "blue" };
const rowChip = (r) => chip(r.live === "not_seen" && !r.override ? "" : STATUS_CHIP[r.status], r.status_label);
const chip = (cls, text) => `<span class="chip ${cls || ""}">${esc(text)}</span>`;

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const todayIndex = () => (new Date().getDay() + 6) % 7; // JavaScript weeks start on Sunday
const dur = (s) => {
  const m = Math.round(s / 60);
  return m < 60 ? `${m} min` : m < 1440 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${Math.floor(m / 1440)} d ${Math.floor((m % 1440) / 60)} h`;
};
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
  closeModal();
  const [, page = "live", id] = location.hash.split("/");
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.page === page));
  const view = $("#view");
  stopStreams(view);
  view.innerHTML = "";
  try {
    if (page === "classes" && id) await classPage(view, id);
    else await (pages[page] || livePage)(view);
  } catch (e) {
    view.innerHTML = `<div class="card error">${esc(e.message)}</div>`;
  }
}
window.addEventListener("hashchange", router);
router();

// ---------- Live ----------
async function livePage(view) {
  view.innerHTML = `
    <div class="page-head"><h1>Live</h1><span class="muted" id="cam-line"></span></div>
    <div class="live-grid">
      <div class="card">
        <div class="camera"><img src="${streamUrl()}" alt="Live camera view"></div>
      </div>
      <div class="card" id="panel"><p class="muted">Loading…</p></div>
    </div>`;
  let shown; // id of the class on screen; null while idle
  every(2000, async () => {
    const cam = await api("/api/camera");
    $("#cam-line").textContent = cam.error ? `⚠ ${cam.error}` : cam.running ? `${cam.source_label} · ${cam.size ? cam.size.join("×") : ""} · ${cam.fps} fps` : `Starting ${cam.source_label}…`;
  });
  every(1500, async () => {
    const now = await api("/api/schedule/now");
    if (!now.class) {
      shown = null;
      showIdle(now.next);
      return;
    }
    const v = await api(`/api/classes/${now.class.id}`);
    if (shown !== now.class.id) {
      shown = now.class.id;
      showRunning(v);
    }
    fillRunning(v);
  });

  function showIdle(next) {
    const panel = $("#panel");
    if (!panel) return;
    const wait = next ? Math.max(0, (Date.parse(next.starts_at) - Date.now()) / 1000) : 0;
    panel.innerHTML = `
      <h2>No class right now</h2>
      <p class="muted">Classes start and end by themselves at the times in the timetable.</p>
      ${next ? `<div class="next"><span class="muted">Next class · in ${dur(wait)}</span><b>${esc(next.course.code)} · ${esc(next.course.title)}</b>
        ${esc(next.day)} ${next.start}–${next.end}${next.room ? ` · Room ${esc(next.room)}` : ""}</div>`
        : `<div class="next">The timetable is empty.</div>`}
      <div class="actions"><a class="btn" href="#/timetable">Timetable</a></div>`;
  }

  function showRunning(v) {
    $("#panel").innerHTML = `
      <div class="live-head">
        <div>${chip("red live", "Live")} <b id="lv-title"></b><div class="muted" id="lv-sub"></div></div>
        <div class="timer" id="lv-timer"></div>
      </div>
      <p class="rules">Anyone in this course the camera recognises during the class is marked present.</p>
      <div class="tiles" id="lv-tiles"></div>
      <div class="list" id="lv-list"></div>
      <div class="actions"><a class="btn" href="#/classes/${v.class.id}">Details</a></div>`;
  }

  function fillRunning(v) {
    const C = v.class;
    if (!$("#lv-title")) return;
    $("#lv-title").textContent = `${C.course.code} · ${C.course.title}`;
    $("#lv-sub").textContent = `${C.room ? `Room ${C.room} · ` : ""}${hm(C.starts_at)}–${hm(C.ends_at)}`;
    $("#lv-timer").textContent = `${mmss(C.elapsed_s)} / ${mmss(C.duration_s)}`;
    const c = C.counts;
    $("#lv-tiles").innerHTML = [["Present", c.present], ["Not seen yet", c.not_seen], ["In course", c.enrolled]]
      .map(([k, n]) => `<div class="tile"><b>${n}</b><span>${k}</span></div>`).join("");
    $("#lv-list").innerHTML = v.rows.map((r) => `
      <div class="list-row">
        <div><div class="nm">${esc(r.name)}</div><div class="sub">${r.seen_at ? `seen at ${hms(r.seen_at)}` : r.has_face ? "not seen yet" : "no face data: mark by hand"}</div></div>
        <div>${rowChip(r)}</div>
      </div>`).join("") || `<p class="muted">Nobody is in this course yet. Add people on the Courses page.</p>`;
  }
}

// ---------- Timetable ----------
function slotFields(courses, s = {}) {
  const opt = (value, label, selected) => `<option value="${value}" ${selected ? "selected" : ""}>${esc(label)}</option>`;
  return `
    <div class="form-grid">
      <label class="wide">Course<select name="course_id" required>${courses.map((c) => opt(c.id, `${c.code} · ${c.title}`, c.id === s.course?.id)).join("")}</select></label>
      <label>Room<input name="room" value="${esc(s.room ?? "")}" placeholder="e.g. 214"></label>
      <label>Day<select name="weekday">${DAYS.map((d, i) => opt(i, d, i === (s.weekday ?? todayIndex()))).join("")}</select></label>
      <label>Starts<input type="time" name="start" value="${s.start ?? ""}" required></label>
      <label>Ends<input type="time" name="end" value="${s.end ?? ""}" required></label>
    </div>`;
}

const slotBody = (f) => ({ course_id: +f.course_id, room: f.room, weekday: +f.weekday, start: f.start, end: f.end });

async function timetablePage(view) {
  const [slots, courses] = await Promise.all([api("/api/timetable"), api("/api/courses")]);
  const byDay = DAYS.map((d, i) => [d, slots.filter((s) => s.weekday === i)]).filter(([, list]) => list.length);
  view.innerHTML = `
    <div class="page-head"><h1>Timetable</h1><span class="muted">Classes start and end by themselves at these times.</span></div>
    <div class="card">
      <h2>Add a class time</h2>
      ${courses.length ? `<form id="add">${slotFields(courses)}<div class="actions"><button class="primary">Add to timetable</button></div></form>`
        : `<p class="muted">Add a course first.</p><div class="actions"><a class="btn" href="#/courses">Courses</a></div>`}
    </div>
    <div class="card"><table>
      <thead><tr><th>Time</th><th>Course</th><th>Room</th><th></th></tr></thead>
      <tbody>${byDay.map(([d, list]) => `<tr class="day-row"><td colspan="4">${d}</td></tr>` + list.map((s) => `
        <tr data-id="${s.id}" class="${s.now ? "now" : ""}">
          <td><b>${s.start}–${s.end}</b>${s.now ? " " + chip("green", "Now") : ""}</td>
          <td>${esc(s.course.code)} · ${esc(s.course.title)}</td>
          <td>${s.room ? esc(s.room) : '<span class="muted">–</span>'}</td>
          <td style="text-align:right;white-space:nowrap"><button class="small" data-edit>Edit</button> <button class="small danger" data-delete>Delete</button></td>
        </tr>`).join("")).join("") || `<tr><td colspan="4" class="muted">No class times yet.</td></tr>`}</tbody>
    </table></div>`;
  const add = $("#add");
  if (add) add.onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api("/api/timetable", { method: "POST", body: slotBody(formData(e.target)) });
      toast("Added to the timetable");
      rerender();
    } catch (err) { toast(err.message, true); }
  };
  view.querySelectorAll("tr[data-id]").forEach((tr) => {
    const s = slots.find((x) => x.id === +tr.dataset.id);
    $("[data-edit]", tr).onclick = () => {
      openModal(`<h2>Edit class time</h2><form id="edit">${slotFields(courses, s)}
        <div class="actions"><button class="primary">Save</button><button type="button" id="edit-cancel">Cancel</button></div></form>`);
      $("#edit-cancel").onclick = closeModal;
      $("#edit").onsubmit = async (e) => {
        e.preventDefault();
        try {
          await api(`/api/timetable/${s.id}`, { method: "PATCH", body: slotBody(formData(e.target)) });
          rerender();
        } catch (err) { toast(err.message, true); }
      };
    };
    $("[data-delete]", tr).onclick = async () => {
      if (!confirm(`Remove ${s.course.code} on ${s.day} ${s.start}–${s.end} from the timetable?`)) return;
      await api(`/api/timetable/${s.id}`, { method: "DELETE" });
      rerender();
    };
  });
}

// ---------- Classes ----------
async function classesPage(view) {
  const list = await api("/api/classes");
  view.innerHTML = `
    <div class="page-head"><h1>Classes</h1><span class="muted">Every class held, started by the timetable.</span></div>
    <div class="card"><table>
      <thead><tr><th>Date</th><th>Time</th><th>Course</th><th>Room</th><th>Status</th><th>Present</th><th>Absent</th></tr></thead>
      <tbody>${list.map((c) => `
        <tr class="click" data-id="${c.id}">
          <td>${day(c.starts_at)}</td><td>${hm(c.starts_at)}–${hm(c.ended_at || c.ends_at)}</td>
          <td>${esc(c.course.code)} · ${esc(c.course.title)}</td><td>${c.room ? esc(c.room) : "–"}</td>
          <td>${c.status === "live" ? chip("red live", "Live") : chip("", "Ended")}</td>
          <td>${c.counts.present} / ${c.counts.enrolled}</td><td>${c.status === "live" ? c.counts.not_seen + " not seen yet" : c.counts.absent}</td>
        </tr>`).join("") || `<tr><td colspan="7" class="muted">No classes yet. They appear here when the timetable starts them.</td></tr>`}</tbody>
    </table></div>`;
  view.querySelectorAll("tr[data-id]").forEach((tr) => (tr.onclick = () => (location.hash = `#/classes/${tr.dataset.id}`)));
}

async function classPage(view, id) {
  const render = async () => {
    const v = await api(`/api/classes/${id}`);
    const C = v.class, c = C.counts, live = C.status === "live";
    view.innerHTML = `
      <div class="page-head">
        <h1>${esc(C.course.code)} · ${esc(C.course.title)}</h1>
        ${live ? chip("red live", "Live") : chip("", "Ended")}
        <span class="muted">${day(C.starts_at)}, ${hm(C.starts_at)}–${hm(C.ended_at || C.ends_at)}${C.room ? ` · Room ${esc(C.room)}` : ""}</span>
      </div>
      <div class="stats" style="grid-template-columns:repeat(3,1fr)">
        <div class="stat"><b>${c.present}/${c.enrolled}</b><span>present</span></div>
        <div class="stat"><b>${live ? c.not_seen : c.absent}</b><span>${live ? "not seen yet" : "absent"}</span></div>
        <div class="stat"><b>${c.excused}</b><span>excused</span></div>
      </div>
      <div class="card"><table>
        <thead><tr><th>Person</th><th>Status</th><th>Seen at</th><th>Correct</th></tr></thead>
        <tbody>${v.rows.map((r) => `
          <tr data-pid="${r.person_id}">
            <td><b>${esc(r.name)}</b>${r.has_face ? "" : '<div class="muted" style="font-size:12px">no face data</div>'}</td>
            <td>${rowChip(r)}</td>
            <td>${hms(r.seen_at)}</td>
            <td><select data-fix>
              <option value="">${r.override ? "Undo correction" : "—"}</option>
              ${["present", "absent", "excused"].map((st) => `<option value="${st}" ${r.override?.status === st ? "selected" : ""}>${st}</option>`).join("")}
            </select></td>
          </tr>`).join("") || `<tr><td colspan="4" class="muted">Nobody is in this course.</td></tr>`}</tbody>
      </table>
      <p class="hint">Present = recognised at least once during the class. Use Correct for anyone the camera missed.</p></div>
      <div class="actions">
        <a class="btn" href="/api/classes/${C.id}/export.csv">Export CSV</a>
        ${live ? '<button class="danger" id="end">End class now</button>' : '<button class="danger" id="del">Delete class</button>'}
      </div>`;
    view.querySelectorAll("tr[data-pid]").forEach((tr) => {
      $("[data-fix]", tr).onchange = async (e) => {
        const status = e.target.value || null;
        let note = "";
        if (status) note = prompt("Reason for the correction (optional):", "") ?? "";
        await api(`/api/classes/${id}/attendance/${tr.dataset.pid}`, { method: "PUT", body: { status, note } });
        render();
      };
    });
    if ($("#end")) $("#end").onclick = async () => {
      if (!confirm("End this class now, before its scheduled end?")) return;
      await api(`/api/classes/${id}/end`, { method: "POST" });
      render();
    };
    if ($("#del")) $("#del").onclick = async () => {
      if (!confirm("Delete this class and its attendance records?")) return;
      await api(`/api/classes/${id}`, { method: "DELETE" });
      location.hash = "#/classes";
    };
    return live;
  };
  if (await render()) timers.push(setInterval(() => render().catch(() => {}), 3000));
}

// ---------- Courses ----------
async function coursesPage(view) {
  const [courses, people] = await Promise.all([api("/api/courses"), api("/api/people")]);
  view.innerHTML = `
    <div class="page-head"><h1>Courses</h1><span class="muted">${courses.length} ${courses.length === 1 ? "course" : "courses"}</span></div>
    <div class="card">
      <h2>Add a course</h2>
      <form class="inline" id="add">
        <label>Code<input name="code" required placeholder="e.g. SE-301"></label>
        <label>Title<input name="title" required placeholder="e.g. Software Design" style="width:300px"></label>
        <button class="primary">Add course</button>
      </form>
    </div>
    ${courses.map((c) => courseCard(c, people)).join("")}`;
  $("#add").onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api("/api/courses", { method: "POST", body: formData(e.target) });
      rerender();
    } catch (err) { toast(err.message, true); }
  };
  view.querySelectorAll(".card[data-id]").forEach((card) => wireCourse(card, courses.find((c) => c.id === +card.dataset.id)));
}

const avatar = (p) => p.pictures?.length ? `<img class="avatar" src="/api/faces/${p.pictures[0]}.jpg" alt="">` : '<span class="avatar"></span>';

function courseCard(c, people) {
  const members = new Set(c.people.map((p) => p.id));
  const others = people.filter((p) => !members.has(p.id));
  const times = c.slots.map((s) => `${s.day} ${s.start}–${s.end}${s.room ? ` · Room ${esc(s.room)}` : ""}`).join(" &nbsp;|&nbsp; ");
  return `
    <div class="card" data-id="${c.id}">
      <div class="card-head">
        <h2>${esc(c.code)} · ${esc(c.title)} <span class="muted">(${c.people.length} ${c.people.length === 1 ? "person" : "people"})</span></h2>
        <div><button class="small" data-edit>Edit</button> <button class="small danger" data-delete>Delete</button></div>
      </div>
      <p class="muted" style="margin:0 0 10px">${times || 'Not in the timetable yet. <a href="#/timetable">Add class times</a>'}</p>
      ${c.people.length ? `<table><thead><tr><th>Name</th><th>Face data</th><th></th></tr></thead><tbody>${c.people.map((p) => `
        <tr data-pid="${p.id}">
          <td>${avatar(p)}<b>${esc(p.display)}</b></td>
          <td>${p.faces ? chip("green", `${p.faces} samples`) : chip("", "none")}</td>
          <td style="text-align:right"><button class="small" data-remove>Remove from course</button></td>
        </tr>`).join("")}</tbody></table>` : `<p class="muted">Nobody in this course yet.</p>`}
      ${others.length ? `<form class="inline" data-add style="margin-top:12px">
          <label>Add a person<select name="person_id">${others.map((p) => `<option value="${p.id}">${esc(p.display)}</option>`).join("")}</select></label>
          <button class="small primary">Add to course</button></form>`
        : people.length ? "" : `<p class="hint">Add people on the <a href="#/people">People</a> page first.</p>`}
    </div>`;
}

function wireCourse(card, c) {
  $("[data-delete]", card).onclick = async () => {
    if (!confirm(`Delete ${c.code}, its timetable and all its classes?`)) return;
    try {
      await api(`/api/courses/${c.id}`, { method: "DELETE" });
      rerender();
    } catch (err) { toast(err.message, true); }
  };
  $("[data-edit]", card).onclick = () => {
    const head = $(".card-head", card);
    head.innerHTML = `<form class="inline" data-rename style="flex:1">
      <label>Code<input name="code" value="${esc(c.code)}" required></label>
      <label style="flex:1">Title<input name="title" value="${esc(c.title)}" required></label>
      <button class="small primary">Save</button><button type="button" class="small" data-cancel>Cancel</button></form>`;
    $("[data-cancel]", head).onclick = () => rerender();
    $("[data-rename]", head).onsubmit = async (e) => {
      e.preventDefault();
      try {
        await api(`/api/courses/${c.id}`, { method: "PATCH", body: formData(e.target) });
        rerender();
      } catch (err) { toast(err.message, true); }
    };
  };
  card.querySelectorAll("tr[data-pid]").forEach((tr) => {
    $("[data-remove]", tr).onclick = async () => {
      await api(`/api/courses/${c.id}/people/${tr.dataset.pid}`, { method: "DELETE" });
      rerender();
    };
  });
  const add = $("[data-add]", card);
  if (add) add.onsubmit = async (e) => {
    e.preventDefault();
    await api(`/api/courses/${c.id}/people`, { method: "POST", body: { person_id: +formData(e.target).person_id } });
    rerender();
  };
}

// ---------- People ----------
async function peoplePage(view) {
  const [people, auto] = await Promise.all([api("/api/people"), api("/api/settings/auto-save")]);
  const unnamed = people.filter((p) => !p.named), named = people.filter((p) => p.named);
  view.innerHTML = `
    <div class="page-head"><h1>People</h1><span class="muted">${people.length} ${people.length === 1 ? "person" : "people"}${unnamed.length ? ` · ${unnamed.length} to name` : ""}</span></div>
    <div class="card">
      <div class="card-head">
        <h2>Add a person</h2>
        <label class="check"><input type="checkbox" id="auto" ${auto.enabled ? "checked" : ""}> Save new faces automatically</label>
      </div>
      <form class="inline" id="add">
        <label>Name<input name="name" required placeholder="Name" style="width:260px"></label>
        <button class="primary">Add and take face</button>
      </form>
      <p class="hint">${auto.enabled
        ? "Anyone the camera sees clearly for a couple of seconds and does not know yet is saved below with face pictures, so you can name them later. Turn this off before showing ClassVision to other people."
        : "Automatic saving is off: only people added here are recognised."}</p>
    </div>
    ${unnamed.length ? `<h2 class="section">To name</h2><div class="people">${unnamed.map((p) => personCard(p, people)).join("")}</div>` : ""}
    <h2 class="section">Named</h2>
    <div class="people">${named.map((p) => personCard(p, people)).join("") || '<p class="muted">Nobody named yet.</p>'}</div>`;

  $("#auto").onchange = async (e) => {
    await api("/api/settings/auto-save", { method: "PUT", body: { enabled: e.target.checked } });
    rerender();
  };
  $("#add").onsubmit = async (e) => {
    e.preventDefault();
    try {
      const p = await api("/api/people", { method: "POST", body: { name: formData(e.target).name } });
      await rerender();
      enrolModal(p);
    } catch (err) { toast(err.message, true); }
  };
  view.querySelectorAll(".person[data-id]").forEach((card) => wirePerson(card, people.find((p) => p.id === +card.dataset.id), people));

  const ids = people.map((p) => `${p.id}:${p.faces}`).join(",");
  every(4000, async () => { // show newly saved faces, unless you are typing
    const now = await api("/api/people");
    const typing = document.activeElement && view.contains(document.activeElement) && document.activeElement.matches("input, select");
    if (!typing && now.map((p) => `${p.id}:${p.faces}`).join(",") !== ids) rerender();
  });
}

function personCard(p, everyone) {
  const others = everyone.filter((o) => o.id !== p.id);
  return `
    <div class="person" data-id="${p.id}">
      <div class="faces">${p.pictures.length ? p.pictures.slice(0, 4).map((f) => `
        <div class="face"><img src="/api/faces/${f}.jpg" alt=""><button type="button" class="x" data-face="${f}" title="Remove this picture">×</button></div>`).join("")
        : '<div class="noface">No pictures</div>'}</div>
      <form class="name-form" data-name>
        <input name="name" value="${esc(p.name)}" placeholder="${esc(p.display)}: type a name">
        <button class="small primary">Save</button>
      </form>
      <div class="meta">${p.faces} face samples · ${p.auto ? "saved automatically" : "added"} ${day(p.created_at)}, ${hm(p.created_at)}</div>
      <div class="person-actions">
        ${others.length ? `<select data-merge><option value="">Same person as…</option>${others.map((o) => `<option value="${o.id}">${esc(o.display)}</option>`).join("")}</select>` : ""}
        <button class="small" data-enrol>Add face</button>
        <button class="small danger" data-delete>Delete</button>
      </div>
    </div>`;
}

function wirePerson(card, p, everyone) {
  $("[data-name]", card).onsubmit = async (e) => {
    e.preventDefault();
    await api(`/api/people/${p.id}`, { method: "PATCH", body: { name: formData(e.target).name } });
    toast("Saved");
    rerender();
  };
  const merge = $("[data-merge]", card);
  if (merge) merge.onchange = async (e) => {
    const target = everyone.find((o) => o.id === +e.target.value);
    if (!target) return;
    if (!confirm(`${p.display} and ${target.display} are the same person? The face pictures and attendance of ${p.display} move to ${target.display}.`)) {
      e.target.value = "";
      return;
    }
    await api(`/api/people/${p.id}/merge`, { method: "POST", body: { into_id: target.id } });
    toast(`Merged into ${target.display}`);
    rerender();
  };
  card.querySelectorAll("[data-face]").forEach((b) => (b.onclick = async () => {
    if (!confirm("Remove this picture and its face sample?")) return;
    await api(`/api/faces/${b.dataset.face}`, { method: "DELETE" });
    rerender();
  }));
  $("[data-enrol]", card).onclick = () => enrolModal(p);
  $("[data-delete]", card).onclick = async () => {
    if (!confirm(`Delete ${p.display}, their face pictures and attendance records?`)) return;
    await api(`/api/people/${p.id}`, { method: "DELETE" });
    rerender();
  };
}

function enrolModal(person) {
  openModal(`
    <h2>Take face: ${esc(person.display)}</h2>
    <div class="camera small"><img src="${streamUrl()}" alt="Camera"></div>
    <ol class="steps">
      <li>Stand or sit in front of the camera, alone in the picture if possible.</li>
      <li>Press <b>Capture</b>, then look at the camera for 3 seconds, turning your head a little.</li>
    </ol>
    <p class="hint" id="enrol-msg">A few face pictures and their face numbers are saved.</p>
    <div class="actions"><button class="primary" id="enrol-go">Capture</button><button id="enrol-done">Done</button></div>`);
  $("#enrol-done").onclick = () => { closeModal(); rerender(); };
  $("#enrol-go").onclick = async () => {
    const btn = $("#enrol-go"), msg = $("#enrol-msg");
    btn.disabled = true;
    msg.textContent = "Capturing… look at the camera.";
    try {
      const r = await api(`/api/people/${person.id}/enrol`, { method: "POST" });
      msg.innerHTML = `<b>Saved ${r.saved} face samples</b> (${r.person.faces} in total). Capture again from another angle, or press Done.`;
    } catch (err) {
      msg.innerHTML = `<span class="error">${esc(err.message)}</span>`;
    } finally {
      btn.disabled = false;
    }
  };
}

// ---------- Camera ----------
async function cameraPage(view) {
  view.innerHTML = `
    <div class="page-head"><h1>Camera</h1></div>
    <div class="card"><h2>Current camera</h2><div id="cam-now" class="muted">…</div></div>
    <div class="card">
      <h2>Choose a camera</h2>
      <p class="muted">Shows every camera this computer can open, with a snapshot, so you can tell which one is the phone.</p>
      <button class="primary" id="find">Find cameras</button>
      <div class="cams" id="found"></div>
      <form class="inline" id="url">
        <label style="flex:1">Or a network stream / video file<input name="source" placeholder="rtsp://… or http://…/video or /path/to/video.mp4"></label>
        <button>Use</button>
      </form>
    </div>
    <div class="card">
      <h2>iPhone as the classroom camera</h2>
      <ol class="steps">
        <li>iPhone and Mac signed in to the same Apple Account, Wi‑Fi and Bluetooth on (or connect them with a cable).</li>
        <li>On the iPhone: Settings › General › AirPlay & Continuity › Continuity Camera on.</li>
        <li>Put the iPhone near the Mac on a stand, in landscape, screen locked, back camera facing the room.</li>
        <li>Press <b>Find cameras</b> and pick the one that shows the iPhone's view.</li>
      </ol>
    </div>`;
  every(2000, async () => {
    const c = await api("/api/camera");
    $("#cam-now").innerHTML = `<b>${esc(c.source_label)}</b> · ${c.error ? `<span class="error">${esc(c.error)}</span>` : c.running ? `${c.size ? c.size.join("×") : ""}, ${c.camera_fps} fps from the camera, ${c.fps} fps processed, ${c.gallery} people recognisable now` : "starting…"}`;
  });
  const use = async (source, label = null) => {
    try {
      await api("/api/camera", { method: "PUT", body: { source: String(source), label } });
      toast(`Using ${label || source}`);
    } catch (err) { toast(err.message, true); }
  };
  $("#find").onclick = async () => {
    const btn = $("#find");
    btn.disabled = true;
    btn.textContent = "Looking for cameras…";
    try {
      const cams = await api("/api/cameras");
      $("#found").innerHTML = cams.map((c, i) => `
        <div class="cam">
          ${c.snapshot ? `<img src="${c.snapshot}" alt="${esc(c.name)}">` : '<img alt="">'}
          <div><span><b>${esc(c.name)}</b> <span class="muted">${esc(c.kind)}</span>${c.snapshot ? "" : '<br><span class="muted">no picture yet</span>'}</span>
          ${c.active ? chip("green", "In use") : `<button class="small" data-use="${i}">Use</button>`}</div>
        </div>`).join("") || `<p class="muted">No cameras found. Check camera access in System Settings › Privacy & Security › Camera.</p>`;
      $("#found").querySelectorAll("[data-use]").forEach((b) => (b.onclick = async () => {
        const c = cams[+b.dataset.use];
        await use(c.source, c.name);
        $("#find").click();
      }));
    } catch (err) { toast(err.message, true); }
    btn.disabled = false;
    btn.textContent = "Find cameras";
  };
  $("#url").onsubmit = (e) => { e.preventDefault(); const s = formData(e.target).source.trim(); if (s) use(s); };
}
