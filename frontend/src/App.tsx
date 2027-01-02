import { Fragment, createContext, useContext, useEffect, useId, useRef, useState } from "react";
import { LANGS, T, pick } from "./i18n";
import { DEFAULT_STYLE, LAMP_STYLES, LampStyle, lampImage } from "./lamps";
import { BindingForm, PRESS_ACTIONS, PressRow, Theme, Trigger, buildBinding, buildSchedule, clampPosition, fmt, isDark, moveId, orderIds, siteSummary, stepTemperature, triggerLabel } from "./logic";

// Home Assistant's panel host sets `hass` (states, entity/device/area registries, callWS/callService).
type St = { entity_id: string; state: string; attributes: Record<string, any> };
type Ctx = { hass: any };
// Area/device registries, fetched once for the whole panel (hass only carries them on newer HA versions).
type Reg = { areas: Record<string, any>; devices: Record<string, any> };
type RegCtx = Ctx & { reg: Reg };

const TABS = ["devices", "automations", "log", "settings"] as const;
type Tab = (typeof TABS)[number];
// Matches DIM_INTERVAL in dim_ramp.py: the same pacing the hold-to-dim ramp uses per tick.
const DRAG_SEND_INTERVAL_MS = 100;
const COVER_FEATURE_SET_POSITION = 4; // CoverEntityFeature.SET_POSITION
const TRANSPORTS = ["auto", "gateway", "ble"] as const;
// The panel's strings, in the language picked under Settings (or HA's).
const TCtx = createContext<T>(LANGS.en[0]);
const useT = () => useContext(TCtx);

const errMsg = (e: any) => e?.message || String(e);
// The filled part of a 0/1-100 slider, for the track drawn in styles.css (native fills differ per browser).
const fill = (v: number, min: number) => ({ "--fill": `${((v - min) / (100 - min)) * 100}%` }) as React.CSSProperties;
const nameOf = (s: St) => s.attributes.friendly_name || s.entity_id;
const byName = (a: { name: string }, b: { name: string }) => a.name.localeCompare(b.name);
const isPlejd = (hass: any, s: St) => hass.entities?.[s.entity_id]?.platform === "plejd" || s.attributes.attribution === "Plejd";
const plejdStates = (hass: any, domain: string, pred: (s: St) => boolean = () => true): St[] =>
  (Object.values(hass.states) as St[])
    .filter((s) => s.entity_id.startsWith(`${domain}.`) && isPlejd(hass, s) && pred(s))
    .sort((a, b) => nameOf(a).localeCompare(nameOf(b)));
const deviceName = (reg: Reg, id: string) => reg.devices[id]?.name_by_user || reg.devices[id]?.name || id;
// A sensor's physical device name ("Hallway"), not its entity name ("Hallway Motion").
const ownerName = (hass: any, reg: Reg, s: St) => {
  const id = hass.entities?.[s.entity_id]?.device_id;
  return id ? deviceName(reg, id) : nameOf(s);
};

export default function App({ hass, narrow }: { hass: any; narrow: boolean }) {
  const [tab, setTab] = useState<Tab>(() => (localStorage.getItem("plejd_tab") === "log" ? "log" : "devices"));
  const go = (x: Tab) => { setTab(x); localStorage.setItem("plejd_tab", x); };
  // Per browser, like HA's own language setting; null follows HA.
  const [lang, setLangState] = useState<string | null>(() => localStorage.getItem("plejd_lang"));
  const setLang = (x: string | null) => { setLangState(x); x ? localStorage.setItem("plejd_lang", x) : localStorage.removeItem("plejd_lang"); };
  const t = pick(hass.locale?.language ?? hass.language, lang);
  const tabLabels: Record<Tab, string> = { devices: t.tab_devices, automations: t.tab_automations, log: t.tab_log, settings: t.tab_settings };
  const [fetched, setFetched] = useState<Reg | null>(null);
  useEffect(() => {
    Promise.all([hass.callWS({ type: "config/area_registry/list" }), hass.callWS({ type: "config/device_registry/list" })])
      .then(([a, d]: any[]) => setFetched({ areas: Object.fromEntries(a.map((x: any) => [x.area_id, x])), devices: Object.fromEntries(d.map((x: any) => [x.id, x])) }))
      .catch((e: any) => console.warn("Plejd panel: failed to load area/device registries", e));
  }, []);
  const ctx = { hass, reg: fetched ?? { areas: hass.areas || {}, devices: hass.devices || {} } };
  // Light / dark / auto, remembered per browser like the language.
  const [theme, setThemeState] = useState<Theme>(() => {
    try { return (localStorage.getItem("plejd_theme") as Theme) || "auto"; } catch { return "auto"; }
  });
  const setTheme = (x: Theme) => {
    setThemeState(x);
    try { x === "auto" ? localStorage.removeItem("plejd_theme") : localStorage.setItem("plejd_theme", x); } catch { /* private mode */ }
  };
  const dark = isDark(theme, hass.themes?.darkMode, window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? false);
  // In the narrow layout HA hides its sidebar and a custom panel has no toolbar: open it from here.
  const toggleMenu = (e: React.MouseEvent) => e.currentTarget.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true }));
  return (
    <TCtx.Provider value={t}>
    <div className={`page ${narrow ? "narrow" : ""} ${dark ? "dark" : ""}`} lang={t.lang}>
      <header className="hero">
        <div className="wrap">
          <div className="hero-top">
            <div className="brand">
              {narrow && <button className="menu" onClick={toggleMenu} aria-label={t.menu} title={t.menu}>☰</button>}
              <Logo /><span className="brand-name">Plejd<small>{t.tagline}</small></span>
            </div>
            <div className="hero-actions">
              <nav className="tabs">
                {TABS.filter((x) => x === "devices" || x === "log").map((x) => <button key={x} className={tab === x ? "on" : ""} aria-current={tab === x ? "page" : undefined} onClick={() => go(x)}>{tabLabels[x]}</button>)}
              </nav>
              <button className="theme-btn" onClick={() => setTheme(dark ? "light" : "dark")}
                title={dark ? t.theme_light : t.theme_dark} aria-label={dark ? t.theme_light : t.theme_dark}>{dark ? "☀️" : "🌙"}</button>
            </div>
          </div>
          <Hero hass={hass} compact={tab !== "devices"} onFaults={() => go("devices")} />
        </div>
      </header>
      <main className="wrap">
      {tab === "devices" && (
        <div className="grid">
          <div className="rooms"><Lights {...ctx} /></div>
          <Scenes {...ctx} /><Climate {...ctx} /><Covers {...ctx} /><Motion {...ctx} /><Health {...ctx} />
        </div>
      )}
      {tab === "automations" && <div className="grid"><Schedules {...ctx} /><AppSchedules {...ctx} /><Bindings {...ctx} /></div>}
      {tab === "log" && <div className="grid"><ActivityLog {...ctx} /></div>}
      {tab === "settings" && <div className="grid"><Settings {...ctx} /><Language lang={lang} setLang={setLang} theme={theme} setTheme={setTheme} /><AddDevice {...ctx} /></div>}
      </main>
    </div>
    </TCtx.Provider>
  );
}

// The panel's mark: a lit bulb over a mesh of three nodes.
function Logo() {
  return (
    <svg className="logo" viewBox="0 0 34 34" aria-hidden="true">
      <rect width="34" height="34" rx="10" fill="rgba(255,255,255,.14)" />
      <circle cx="17" cy="14" r="8.5" fill="#ffd27a" opacity=".28" />
      <path d="M17 6.5a6.5 6.5 0 0 0-3.9 11.7c.6.5.9 1.1.9 1.8v.7h6v-.7c0-.7.3-1.3.9-1.8A6.5 6.5 0 0 0 17 6.5z" fill="#ffd27a" />
      <rect x="14" y="22" width="6" height="2.2" rx="1.1" fill="#fff" opacity=".92" />
      <rect x="14.8" y="25.2" width="4.4" height="2" rx="1" fill="#fff" opacity=".75" />
    </svg>
  );
}

// The hero's headline: how many lights are on right now, and the site at a glance.
// Compact on the other tabs: just the headline and the status chips, so the tab's own content starts higher.
function Hero({ hass, compact, onFaults }: Ctx & { compact: boolean; onFaults: () => void }) {
  const t = useT();
  const rooms = useRooms(hass);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const states = (Object.values(hass.states) as St[]).filter((s) => isPlejd(hass, s));
  const sum = siteSummary(states, rooms);
  const allOff = () => {
    setBusy(true); setError("");
    hass.callService("plejd_panel", "all_off", {})
      .catch((e: any) => setError(fmt(t.site_off_failed, { error: errMsg(e) })))
      .finally(() => setBusy(false));
  };
  const headline = rooms === null ? t.hero_loading : sum.lightsOn === 0 ? t.hero_none : sum.lightsOn === 1 ? t.hero_on_one : fmt(t.hero_on, { n: sum.lightsOn });
  const link = sum.connection === "gateway" || sum.connection === "ble" ? "ok" : sum.connection === "disconnected" ? "bad" : "";
  return (
    <div className={`hero-main ${compact ? "compact" : ""}`}>
      <div className="hero-head">
        {!compact && <div className="hero-kicker">{t.hero_now}</div>}
        <div className="hero-title">{headline}</div>
        {!compact && sum.litRooms.length > 0 && <div className="hero-sub">{fmt(t.hero_lit_in, { rooms: sum.litRooms.join(" · ") })}</div>}
        {error && <div className="hero-error">{error}</div>}
      </div>
      <div className="hero-side">
        <span className={`chip status ${link}`}><span className="chip-dot" />{t[`conn_${sum.connection}`]}</span>
        {sum.faults > 0
          ? <button className="chip status warn" onClick={onFaults}><span className="chip-dot" />{fmt(t.faults_n, { n: sum.faults })}</button>
          : <span className="chip status ok"><span className="chip-dot" />{t.all_ok}</span>}
        {sum.lightsOn > 0 && <button className="hero-btn" disabled={busy} onClick={allOff}>⏻ {t.site_off}</button>}
      </div>
      {!compact && <div className="hero-stats">
        <div className="hero-stat"><span className="label">{t.stat_lights}</span><b>{rooms === null ? "–" : sum.lightsOn}<small> / {rooms === null ? "–" : sum.lights}</small></b></div>
        <div className="hero-stat"><span className="label">{t.stat_rooms}</span><b>{rooms === null ? "–" : sum.roomsOn}<small> / {rooms === null ? "–" : sum.rooms}</small></b></div>
        <div className="hero-stat"><span className="label">{t.stat_scenes}</span><b>{sum.scenes}</b></div>
      </div>}
    </div>
  );
}

// The Plejd rooms for the hero's counts; retried while Plejd is still starting (like the room cards).
function useRooms(hass: any): Room[] | null {
  const [rooms, setRooms] = useState<Room[] | null>(null);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    const sub = hass.connection.subscribeEvents(() => setVersion((v) => v + 1), "plejd_rooms_changed");
    return () => { sub.then((unsub: () => void) => unsub()).catch(() => {}); };
  }, []);
  useEffect(() => {
    let cancelled = false;
    let timer = 0;
    const load = () => hass.callWS({ type: "plejd_panel/rooms" })
      .then((r: any) => { if (!cancelled) setRooms(r.rooms); })
      .catch(() => { if (!cancelled) timer = window.setTimeout(load, 5000); });
    load();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [hass.entities, version]);
  return rooms;
}

function Card({ title, count, wide, info, children }: { title: string; count?: number; wide?: boolean; info?: string; children: React.ReactNode }) {
  return (
    <section className={`card ${wide ? "wide" : ""}`}>
      <div className="card-head"><h2>{title}{info && <Info text={info} />}</h2>{count != null && <span className="count">{count}</span>}</div>
      {children}
    </section>
  );
}

// A section's explanation behind an ⓘ: shown on hover or keyboard focus on a desktop, toggled by a tap on a phone.
function Info({ text }: { text: string }) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <span className={`info ${open ? "open" : ""}`} onKeyDown={(e) => { if (e.key === "Escape") setOpen(false); }}>
      <button type="button" className="info-btn" aria-label={t.more_info} aria-expanded={open} aria-describedby={id}
        onClick={() => setOpen((o) => !o)}>i</button>
      <span className="info-pop" role="tooltip" id={id}>{text}</span>
    </span>
  );
}

// A heading inside a card, with its explanation behind an ⓘ.
const H3 = ({ title, info }: { title: string; info?: string }) => <h3>{title}{info && <Info text={info} />}</h3>;

const Empty = ({ text }: { text: string }) => <p className="muted">{text}</p>;

// ── devices ─────────────────────────────────────────────────────────────────

type Room = { room_id: string; name: string; entity_id: string | null; lights: string[] };

// Lights grouped by their Plejd room, as in the app. The room header drives the room's own group light
// (one mesh command for the whole room); inside, each light is a tile drawn as its configured lamp.
function Lights({ hass }: Ctx) {
  const t = useT();
  const [rooms, setRooms] = useState<Room[] | null>(null);
  const [styles, setStyles] = useState<Record<string, LampStyle>>({});
  const [error, setError] = useState("");
  const [saveError, setSaveError] = useState("");
  // Edit mode: everything is a draft until Save; Cancel drops it.
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState(false);
  const [drag, setDrag] = useState<string | null>(null);
  const [layout, setLayout] = useState<{ order: string[]; sizes: Record<string, number> }>({ order: [], sizes: {} });
  // Editing needs the saved layout: a draft started from the defaults would overwrite it on Save.
  const [layoutLoaded, setLayoutLoaded] = useState(false);
  // Bumped by plejd_rooms_changed (fired on every Plejd entry setup: room renames/moves, site syncs).
  const [roomsVersion, setRoomsVersion] = useState(0);
  useEffect(() => {
    const sub = hass.connection.subscribeEvents(() => setRoomsVersion((v) => v + 1), "plejd_rooms_changed");
    return () => { sub.then((unsub: () => void) => unsub()).catch(() => {}); };
  }, []);
  // The server's last confirmed styles, and a per-light counter so only the newest save's failure rolls back.
  const confirmed = useRef<Record<string, LampStyle>>({});
  const saveSeq = useRef<Record<string, number>>({});
  // Bumped on every lamp-type edit: a style read that started before an edit is stale once it lands.
  const edits = useRef(0);
  // Saves still in flight: a read started or answered meanwhile may not include them yet.
  const pendingSaves = useRef(0);
  // Plejd may still be starting or reloading (the panel registers before its commands do): keep
  // retrying instead of treating a failure as "no rooms", which would lump every light together.
  // Reloaded whenever HA's entity registry changes (hass.entities is replaced only then), so a
  // renamed entity_id stays in its room and keeps its lamp type.
  useEffect(() => {
    let cancelled = false;
    let timer = 0;
    let styleTimer = 0;
    const load = () => hass.callWS({ type: "plejd_panel/rooms" })
      .then((r: any) => { if (!cancelled) { setRooms(r.rooms); setError(""); } })
      .catch((e: any) => { if (!cancelled) { setError(errMsg(e)); timer = window.setTimeout(load, 5000); } });
    // Lamp styles are cosmetic and load on their own: until they do, every lamp keeps the default look.
    const loadStyles = () => {
      const startedAt = edits.current;
      const startedDuringSave = pendingSaves.current > 0;
      return hass.callWS({ type: "plejd_panel/light_styles/get" })
        .then((r: any) => {
          if (cancelled) return;
          // An edit or save overlapped this read, so it may predate that write: read again once things
          // settle instead (the rollback of a failed edit needs a confirmed baseline to fall back to).
          if (edits.current !== startedAt || startedDuringSave || pendingSaves.current > 0) {
            styleTimer = window.setTimeout(loadStyles, 1000);
            return;
          }
          confirmed.current = r.styles || {};
          setStyles(confirmed.current);
        })
        .catch((e: any) => {
          if (cancelled) return;
          console.warn("Plejd panel: could not load lamp types, retrying", e);
          styleTimer = window.setTimeout(loadStyles, 5000);
        });
    };
    load();
    loadStyles();
    // Card order/sizes are cosmetic: until they load, the cards use their natural order and size.
    let layoutTimer = 0;
    const loadLayout = () => hass.callWS({ type: "plejd_panel/room_layout/get" })
      .then((r: any) => { if (!cancelled) { setLayout(r); setLayoutLoaded(true); } })
      .catch((e: any) => {
        if (cancelled) return;
        console.warn("Plejd panel: could not load the card layout, retrying", e);
        layoutTimer = window.setTimeout(loadLayout, 5000);
      });
    loadLayout();
    return () => { cancelled = true; clearTimeout(timer); clearTimeout(styleTimer); clearTimeout(layoutTimer); };
  }, [hass.entities, roomsVersion]);
  const setStyle = (entity_id: string, style: LampStyle): Promise<void> => {
    edits.current++;
    pendingSaves.current++;
    const seq = (saveSeq.current[entity_id] = (saveSeq.current[entity_id] || 0) + 1);
    const latest = () => saveSeq.current[entity_id] === seq;
    setStyles((cur) => ({ ...cur, [entity_id]: style }));
    return hass.callWS({ type: "plejd_panel/light_styles/set", entity_id, style })
      .then((r: any) => {
        confirmed.current = r.styles;
        // An older save finishing after a newer pick must not overwrite that pick on screen.
        setStyles((cur) => (latest() ? r.styles : { ...r.styles, [entity_id]: cur[entity_id] }));
        setSaveError("");
      })
      .catch((e: any) => {
        if (!latest()) return; // a newer pick is in flight; it decides what this lamp shows
        // Not saved: put the lamp back to what the server last confirmed.
        setStyles((cur) => {
          const next = { ...cur };
          if (confirmed.current[entity_id]) next[entity_id] = confirmed.current[entity_id];
          else delete next[entity_id];
          return next;
        });
        setSaveError(fmt(t.lamp_save_failed, { error: errMsg(e) }));
        throw e;
      })
      .finally(() => { pendingSaves.current--; });
  };

  const lights = plejdStates(hass, "light");
  if (rooms === null) return <Card title={t.lights} wide><Empty text={error ? fmt(t.waiting, { error }) : t.loading} /></Card>;
  const roomLights = new Set(rooms.map((r) => r.entity_id));
  const grouped = new Set(rooms.flatMap((r) => r.lights));
  const others = lights.filter((s) => !roomLights.has(s.entity_id) && !grouped.has(s.entity_id)).map((s) => s.entity_id);
  const all: Room[] = [...rooms.filter((r) => r.lights.length), ...(others.length ? [{ room_id: "", name: rooms.length ? t.other_lights : t.lights, entity_id: null, lights: others }] : [])];
  const view = draft ?? { order: layout.order, sizes: layout.sizes };
  const byId = Object.fromEntries(all.map((r) => [r.room_id, r]));
  const cards = orderIds(all.map((r) => r.room_id), view.order).map((id) => byId[id]);
  const sizeOf = (r: Room) => view.sizes[r.room_id] ?? (r.lights.length > 3 ? 2 : 1);

  const startEdit = () => {
    const nameOf_ = (id: string) => nameOf(hass.states[id] ?? { entity_id: id, state: "", attributes: {} });
    const start = {
      order: cards.map((r) => r.room_id),
      sizes: Object.fromEntries(cards.map((r) => [r.room_id, sizeOf(r)])),
      roomNames: Object.fromEntries(rooms.map((r) => [r.room_id, r.name])),
      lightNames: Object.fromEntries(all.flatMap((r) => r.lights).map((id) => [id, nameOf_(id)])),
      styles: { ...styles },
    };
    // Only fields that differ from this snapshot are saved: a name changed elsewhere meanwhile isn't undone.
    setDraft({ ...start, base: start });
    setSaveError("");
  };
  const saveEdit = async () => {
    if (!draft) return;
    const { base } = draft;
    const changed = <K extends string>(now: Record<K, string>, was: Record<K, string>) =>
      (Object.keys(now) as K[]).filter((k) => now[k] !== was[k]);
    const lightRenames = changed(draft.lightNames, base.lightNames);
    const roomRenames = changed(draft.roomNames, base.roomNames);
    if ([...lightRenames.map((k) => draft.lightNames[k]), ...roomRenames.map((k) => draft.roomNames[k])].some((n) => !n.trim())) {
      setSaveError(t.err_blank_name);
      return;
    }
    setBusy(true);
    setSaveError("");
    const errors: string[] = [];
    const attempt = async (job: () => Promise<unknown>) => { try { await job(); } catch (e) { errors.push(errMsg(e)); } };
    const layoutChanged = JSON.stringify([draft.order, draft.sizes]) !== JSON.stringify([base.order, base.sizes]);
    // Cosmetic and local: in parallel.
    await Promise.all([
      ...(layoutChanged ? [attempt(() => hass.callWS({ type: "plejd_panel/room_layout/set", order: draft.order, sizes: draft.sizes }).then((r: any) => setLayout(r)))] : []),
      ...Object.entries(draft.styles)
        .filter(([id, style]) => style !== (base.styles[id] ?? DEFAULT_STYLE))
        .map(([id, style]) => attempt(() => setStyle(id, style))),
    ]);
    // Renames write to the Plejd cloud: one at a time, lights before rooms (a room rename reloads the
    // integration, and a light rename can't run while it does).
    for (const id of lightRenames) await attempt(() => hass.callWS({ type: "plejd_panel/lights/rename", entity_id: id, name: draft.lightNames[id].trim() }));
    for (const id of roomRenames) await attempt(() => hass.callService("plejd_panel", "update_room", { room_id: id, title: draft.roomNames[id].trim() }));
    setBusy(false);
    if (errors.length) setSaveError(fmt(t.edit_save_failed, { error: errors.join("; ") }));
    else setDraft(null);
  };
  const patch = (p: Partial<Draft>) => setDraft((d) => (d ? { ...d, ...p } : d));
  const edit = draft && {
    draft,
    patch,
    move: (id: string, to: number) => patch({ order: moveId(draft.order, id, to) }),
    drag,
    setDrag,
  };

  return (
    <>
      <div className="rooms-bar">
        <h2 className="grow">{t.lights}</h2>
        {draft ? (
          <>
            <span className="muted">{t.edit_hint}</span>
            <button className="btn ghost" disabled={busy} onClick={() => { setDraft(null); setSaveError(""); }}>{t.cancel}</button>
            <button className="btn" disabled={busy} onClick={saveEdit}>{busy ? t.saving : t.save}</button>
          </>
        ) : (
          <button className="btn ghost" onClick={startEdit} disabled={!layoutLoaded} aria-label={t.edit_lights}>✎ {t.edit}</button>
        )}
      </div>
      {saveError && <Card title={t.lights} wide><p className="error">{saveError}</p></Card>}
      {cards.map((r, i) => <RoomCard key={r.room_id || "other"} hass={hass} room={r} index={i} count={cards.length} size={sizeOf(r)}
        styles={draft?.styles ?? styles} edit={edit || null} />)}
      {!cards.length && <Card title={t.lights} wide><Empty text={t.no_lights} /></Card>}
    </>
  );
}

type DraftFields = { order: string[]; sizes: Record<string, number>; roomNames: Record<string, string>; lightNames: Record<string, string>; styles: Record<string, LampStyle> };
type Draft = DraftFields & { base: DraftFields }; // base: the values when editing started
type Edit = { draft: Draft; patch: (p: Partial<Draft>) => void; move: (id: string, to: number) => void; drag: string | null; setDrag: (id: string | null) => void };

function RoomCard({ hass, room, index, count, size, styles, edit }: Ctx & {
  room: Room; index: number; count: number; size: number; styles: Record<string, LampStyle>; edit: Edit | null;
}) {
  const t = useT();
  const members = room.lights.map((id) => hass.states[id] as St | undefined).filter(Boolean) as St[];
  const onCount = members.filter((s) => s.state === "on").length;
  const roomState = room.entity_id ? (hass.states[room.entity_id] as St | undefined) : undefined;
  const id = room.room_id;
  // Desktop: drag a card onto another to take its place. Touch/keyboard: the arrow buttons.
  const dnd = edit ? {
    draggable: true,
    onDragStart: (e: React.DragEvent) => { e.dataTransfer.effectAllowed = "move"; edit.setDrag(id); },
    onDragEnd: () => edit.setDrag(null),
    onDragOver: (e: React.DragEvent) => { if (edit.drag !== null && edit.drag !== id) e.preventDefault(); },
    onDrop: (e: React.DragEvent) => { e.preventDefault(); if (edit.drag !== null) edit.move(edit.drag, edit.draft.order.indexOf(id)); edit.setDrag(null); },
  } : {};
  return (
    <section className={`card room size-${size} ${edit ? "editing" : ""} ${edit?.drag === id ? "dragging" : ""}`} {...dnd}>
      <div className="room-head">
        {edit && <span className="handle" aria-hidden="true">⠿</span>}
        <div className="grow">
          {edit && id ? (
            <input className="name-input" value={edit.draft.roomNames[id] ?? room.name} aria-label={fmt(t.rename, { name: room.name })}
              onChange={(e) => edit.patch({ roomNames: { ...edit.draft.roomNames, [id]: e.target.value } })} />
          ) : <h2>{room.name}</h2>}
          {!edit && <span className="muted">{onCount ? fmt(t.on_count, { on: onCount, total: members.length }) : t.all_off}</span>}
        </div>
        {edit ? (
          <div className="edit-tools">
            <button className="icon" disabled={index === 0} aria-label={fmt(t.move_earlier, { name: room.name })} onClick={() => edit.move(id, index - 1)}>◀</button>
            <button className="icon" disabled={index === count - 1} aria-label={fmt(t.move_later, { name: room.name })} onClick={() => edit.move(id, index + 1)}>▶</button>
            <div className="seg" role="radiogroup" aria-label={t.card_size}>
              {[1, 2, 3].map((n) => (
                <button key={n} role="radio" aria-checked={size === n} className={size === n ? "on" : ""}
                  onClick={() => edit.patch({ sizes: { ...edit.draft.sizes, [id]: n } })}>{t.sizes[n - 1]}</button>
              ))}
            </div>
          </div>
        ) : roomState ? <RoomControl hass={hass} s={roomState} /> : <GroupSwitch hass={hass} members={members} name={room.name} />}
      </div>
      <div className="tiles">
        {members.map((s) => <LightTile key={s.entity_id} hass={hass} s={s} style={styles[s.entity_id] ?? DEFAULT_STYLE} edit={edit} />)}
      </div>
    </section>
  );
}

// The Plejd room light: a switch, plus a slider when any member dims.
function RoomControl({ hass, s }: Ctx & { s: St }) {
  const t = useT();
  const l = useLight(hass, s);
  return (
    <div className="room-control">
      {l.dimmable && <input type="range" min={1} max={100} value={l.pct} style={fill(l.pct, 1)} disabled={l.unavailable} className={l.on ? "" : "idle"}
        aria-label={fmt(t.brightness, { name: nameOf(s) })} onChange={(e) => l.slide(Number(e.target.value))} />}
      <button type="button" role="switch" aria-checked={l.on} aria-label={fmt(l.on ? t.turn_off : t.turn_on, { name: nameOf(s) })}
        className={`switch ${l.on ? "on" : ""}`} disabled={l.unavailable} onClick={l.toggle} />
    </div>
  );
}

// Lights outside any Plejd room have no group light; switch them together with one service call.
function GroupSwitch({ hass, members, name }: Ctx & { members: St[]; name: string }) {
  const t = useT();
  const on = members.some((s) => s.state === "on");
  const toggle = () => hass.callService("light", on ? "turn_off" : "turn_on", { entity_id: members.map((s) => s.entity_id) })
    .catch((e: any) => console.warn("Plejd panel: failed to switch", name, e));
  return <button type="button" role="switch" aria-checked={on} aria-label={fmt(on ? t.turn_off : t.turn_on, { name })} className={`switch ${on ? "on" : ""}`} onClick={toggle} />;
}

function LightTile({ hass, s, style, edit }: Ctx & { s: St; style: LampStyle; edit: Edit | null }) {
  const t = useT();
  const l = useLight(hass, s);
  const id = s.entity_id;
  return (
    <div className={`tile ${l.on ? "lit" : ""} ${l.unavailable ? "off" : ""}`}>
      {/* No switching while editing: a tap there is meant for the fields, not the light. */}
      <button className="lamp" onClick={l.toggle} disabled={l.unavailable || !!edit} aria-label={fmt(l.on ? t.turn_off : t.turn_on, { name: nameOf(s) })}>
        <img src={lampImage(style, l.on ? (l.dimmable ? l.pct / 100 : 1) : 0)} alt="" draggable={false} />
      </button>
      {edit ? (
        <>
          <input className="name-input small" value={edit.draft.lightNames[id] ?? nameOf(s)} aria-label={fmt(t.rename, { name: nameOf(s) })}
            onChange={(e) => edit.patch({ lightNames: { ...edit.draft.lightNames, [id]: e.target.value } })} />
          <select value={style} aria-label={fmt(t.lamp_type_for, { name: nameOf(s) })}
            onChange={(e) => edit.patch({ styles: { ...edit.draft.styles, [id]: e.target.value as LampStyle } })}>
            {LAMP_STYLES.map((st) => <option key={st} value={st}>{t.lamps[st]}</option>)}
          </select>
        </>
      ) : (
        <>
          <div className="tile-name" title={nameOf(s)}>{nameOf(s)}</div>
          <div className="muted">{l.level}</div>
          {l.dimmable && <input type="range" min={1} max={100} value={l.pct} style={fill(l.pct, 1)} disabled={l.unavailable} className={l.on ? "" : "idle"}
            aria-label={fmt(t.brightness, { name: nameOf(s) })} onChange={(e) => l.slide(Number(e.target.value))} />}
        </>
      )}
    </div>
  );
}

// Optimistic on/brightness until hass's own push catches up: a repeated click lands well within the
// round-trip, so reading hass.states would resend the pre-click state instead of alternating.
function useLight(hass: any, s: St) {
  const t = useT();
  const id = s.entity_id;
  const unavailable = s.state === "unavailable";
  const bri = s.attributes.brightness;
  const realOn = s.state === "on";
  const realPct = bri != null ? Math.round((bri / 255) * 100) : 100;
  const [onOverride, setOnOverride] = useState<boolean | null>(null);
  const [pctOverride, setPctOverride] = useState<number | null>(null);
  // Bumped per command so a failure only rolls back if nothing newer superseded it.
  const token = useRef(0);
  // One brightness send in flight at a time (sends can land out of order), keeping only the latest queued.
  const send = useRef({ sending: false, queued: null as number | null, last: 0, timer: 0, pending: null as number | null });
  useEffect(() => { if (onOverride === realOn) setOnOverride(null); }, [realOn, onOverride]);
  useEffect(() => { if (pctOverride === realPct) setPctOverride(null); }, [realPct, pctOverride]);
  // Leaving mid-drag (tab switch, navigation) must still send the last value the throttle was holding back.
  const flush = useRef<() => void>(() => {});
  useEffect(() => () => flush.current(), []);

  const on = onOverride ?? realOn;
  const pct = pctOverride ?? realPct;
  const dimmable = Array.isArray(s.attributes.supported_color_modes) ? s.attributes.supported_color_modes.includes("brightness") : bri != null;
  const level = unavailable ? t.state_unavailable : on && bri != null ? `${pct}%` : on ? t.state_on : t.state_off;

  const toggle = () => {
    if (unavailable) return;
    const t = ++token.current;
    setOnOverride(!on);
    hass.callService("light", on ? "turn_off" : "turn_on", { entity_id: id }).catch((e: any) => {
      console.warn("Plejd panel: failed to toggle light", id, e);
      if (token.current === t) setOnOverride(null);
    });
  };
  const sendPct = (p: number) => {
    const st = send.current;
    const t = ++token.current;
    setOnOverride(true); // brightness_pct always turns the light on
    setPctOverride(p);
    if (st.sending) { st.queued = p; return; }
    st.sending = true;
    hass.callService("light", "turn_on", { entity_id: id, brightness_pct: p })
      .catch((e: any) => {
        console.warn("Plejd panel: failed to set brightness", id, e);
        if (token.current === t) { setPctOverride(null); setOnOverride(null); }
      })
      .finally(() => {
        st.sending = false;
        if (st.queued !== null) { const next = st.queued; st.queued = null; sendPct(next); }
      });
  };
  // Live while dragging, throttled so a fast drag doesn't flood the mesh; the trailing send ships the final value.
  const slide = (p: number) => {
    const st = send.current;
    setPctOverride(p);
    clearTimeout(st.timer);
    const wait = DRAG_SEND_INTERVAL_MS - (Date.now() - st.last);
    st.pending = p;
    const fire = () => { st.last = Date.now(); st.pending = null; sendPct(p); };
    if (wait <= 0) fire();
    else st.timer = window.setTimeout(fire, wait);
  };
  flush.current = () => {
    clearTimeout(send.current.timer);
    if (send.current.pending !== null) sendPct(send.current.pending);
  };
  return { on, pct, dimmable, level, unavailable, toggle, slide };
}

function Climate({ hass }: Ctx) {
  const t = useT();
  const climates = plejdStates(hass, "climate");
  return (
    <Card title={t.climate} count={climates.length}>
      {climates.map((s) => <ClimateRow key={s.entity_id} hass={hass} s={s} />)}
      {!climates.length && <Empty text={t.no_climate} />}
    </Card>
  );
}

function ClimateRow({ hass, s }: Ctx & { s: St }) {
  const t = useT();
  const real = s.attributes.temperature;
  // Optimistic setpoint so quick taps accumulate instead of all stepping from the same stale value.
  const [override, setOverride] = useState<number | null>(null);
  useEffect(() => { if (override === real) setOverride(null); }, [real, override]);
  const target = override ?? real;
  const disabled = target == null || s.state === "unavailable";
  const step = (dir: 1 | -1) => {
    const next = stepTemperature(target, dir, s.attributes);
    setOverride(next);
    hass.callService("climate", "set_temperature", { entity_id: s.entity_id, temperature: next }).catch((e: any) => {
      console.warn("Plejd panel: failed to set climate temperature", e);
      setOverride((cur) => (cur === next ? null : cur));
    });
  };
  return (
    <div className="row line">
      <span className="grow">{nameOf(s)}</span>
      <button className="btn small" disabled={disabled} onClick={() => step(-1)} aria-label={t.temp_down}>−</button>
      <span className="temp">{target != null ? `${target}°C` : "—"}</span>
      <button className="btn small" disabled={disabled} onClick={() => step(1)} aria-label={t.temp_up}>+</button>
    </div>
  );
}

function Covers({ hass }: Ctx) {
  const t = useT();
  const covers = plejdStates(hass, "cover");
  return (
    <Card title={t.covers} count={covers.length}>
      {covers.map((s) => <CoverRow key={s.entity_id} hass={hass} s={s} />)}
      {!covers.length && <Empty text={t.no_covers} />}
    </Card>
  );
}

function CoverRow({ hass, s }: Ctx & { s: St }) {
  const t = useT();
  const id = s.entity_id;
  const unavailable = s.state === "unavailable";
  const position = clampPosition(s.attributes.current_position);
  // Plejd covers are assumed_state with no position read-back: remember what we last commanded
  // (only once HA accepted it), else the slider would fall back to "unknown" after every command.
  const [commanded, setCommanded] = useState<number | null>(null);
  const [drag, setDrag] = useState<number | null>(null);
  const token = useRef(0);
  const known = position ?? commanded;
  const canSetPosition = Boolean((s.attributes.supported_features || 0) & COVER_FEATURE_SET_POSITION);

  const command = (service: string, data: Record<string, any>, newPosition: number | null) => {
    const t = ++token.current;
    hass.callService("cover", service, { entity_id: id, ...data })
      .then(() => { if (newPosition != null && token.current === t) setCommanded(newPosition); })
      .catch((e: any) => console.warn(`Plejd panel: ${service} failed for ${id}`, e));
  };
  // Send once per committed value: the native "change" event (pointer release, key step, assistive tech),
  // not React's onChange, which fires on every drag tick.
  const slider = useRef<HTMLInputElement>(null);
  const commit = useRef(() => {});
  commit.current = () => {
    const p = Number(slider.current!.value);
    command("set_cover_position", { position: p }, p);
    setDrag(null);
  };
  useEffect(() => {
    const el = slider.current;
    const onCommit = () => commit.current();
    el?.addEventListener("change", onCommit);
    return () => el?.removeEventListener("change", onCommit);
  }, [canSetPosition]);

  return (
    <div className="row">
      <div className="line">
        <span className="grow">{nameOf(s)}</span>
        <span className="count">{unavailable ? t.state_unavailable : position != null ? `${position}%` : ({ open: t.cover_open, closed: t.cover_closed, opening: t.cover_opening, closing: t.cover_closing, unknown: t.cover_unknown } as Record<string, string>)[s.state] ?? s.state}</span>
      </div>
      <div className="line" style={{ marginTop: 8 }}>
        <button className="btn" disabled={unavailable} onClick={() => command("open_cover", {}, 100)}>{t.open}</button>
        <button className="btn ghost" disabled={unavailable} onClick={() => command("stop_cover", {}, null)}>{t.stop}</button>
        <button className="btn" disabled={unavailable} onClick={() => command("close_cover", {}, 0)}>{t.close}</button>
        {canSetPosition && <input ref={slider} type="range" min={0} max={100} value={drag ?? known ?? 50} style={fill(drag ?? known ?? 50, 0)} disabled={unavailable}
          aria-label={fmt(t.position, { name: nameOf(s) })} onChange={(e) => setDrag(Number(e.target.value))} onPointerCancel={() => setDrag(null)} />}
      </div>
    </div>
  );
}

function Scenes({ hass }: Ctx) {
  const t = useT();
  const scenes = plejdStates(hass, "scene");
  const [error, setError] = useState("");
  const activate = (id: string) => {
    setError("");
    hass.callService("scene", "turn_on", { entity_id: id }).catch((e: any) => setError(fmt(t.scene_failed, { error: errMsg(e) })));
  };
  return (
    <Card title={t.scenes} count={scenes.length}>
      {scenes.map((s) => (
        <div key={s.entity_id} className="row line">
          <span className="grow">{nameOf(s)}</span>
          <button className="btn" onClick={() => activate(s.entity_id)}>{t.activate}</button>
        </div>
      ))}
      {!scenes.length && <Empty text={t.no_scenes} />}
      {error && <p className="error">{error}</p>}
    </Card>
  );
}

function Motion({ hass, reg }: RegCtx) {
  const t = useT();
  const sensors = plejdStates(hass, "binary_sensor", (s) => s.attributes.device_class === "motion");
  const lux = (s: St) => {
    const deviceId = hass.entities?.[s.entity_id]?.device_id;
    const sensor = deviceId && (Object.values(hass.states) as St[]).find((x) =>
      x.entity_id.startsWith("sensor.") && x.attributes.device_class === "illuminance" && hass.entities?.[x.entity_id]?.device_id === deviceId);
    return sensor && !["unavailable", "unknown"].includes(sensor.state) ? ` · ${sensor.state} lx` : "";
  };
  return (
    <Card title={t.motion} count={sensors.length}>
      {sensors.map((s) => (
        <div key={s.entity_id} className="row line">
          <span className={`dot ${s.state === "on" ? "on" : ""}`} />
          <span className="grow">{ownerName(hass, reg, s)}</span>
          <span className="count">{["unavailable", "unknown"].includes(s.state) ? t.unavailable : s.state === "on" ? t.detected : t.clear}{lux(s)}</span>
        </div>
      ))}
      {!sensors.length && <Empty text={t.no_motion} />}
    </Card>
  );
}

function Health({ hass, reg }: RegCtx) {
  const t = useT();
  const faulted = plejdStates(hass, "binary_sensor", (s) => s.attributes.device_class === "problem" && s.state === "on")
    .map((s) => ({ id: s.entity_id, name: ownerName(hass, reg, s), flags: (s.attributes.active_faults || []).map((f: string) => t.faults[f] ?? f.replace(/_/g, " ")).join(", ") }))
    .sort(byName);
  return (
    <Card title={t.health} count={faulted.length}>
      {faulted.map((f) => (
        <div key={f.id} className="row line"><span className="dot bad" /><span className="grow">{f.name}</span><span className="count">{f.flags}</span></div>
      ))}
      {!faulted.length && <Empty text={t.all_healthy} />}
    </Card>
  );
}

// ── automations ─────────────────────────────────────────────────────────────

type AppSchedule = {
  schedule_id: string; scene_name: string | null; devices: string[]; scheduled_days: number[]; fade_time: number;
  activated: boolean; sunset_offset: number; sunrise_offset: number; from_app: boolean;
  night_reduction: { start_time: string | null; end_time: string | null; weekend_start_time: string | null; weekend_end_time: string | null } | null;
};

const offset = (min: number) => (min ? `${min > 0 ? "+" : "−"}${Math.abs(min)} min` : "±0");

// Read-only for now: editing an app-made schedule from HA needs its trigger semantics confirmed first (#120).
function AppSchedules({ hass }: Ctx) {
  const t = useT();
  const [list, setList] = useState<AppSchedule[] | null>(null);
  const [error, setError] = useState("");
  const load = () => {
    setError("");
    hass.callWS({ type: "plejd_panel/schedules/cloud" })
      .then((r: any) => setList(r.schedules || []))
      .catch((e: any) => setError(fmt(t.app_schedules_failed, { error: errMsg(e) })));
  };
  useEffect(load, []);
  return (
    <Card title={t.app_schedules} wide info={t.app_schedules_lead}>
      {error ? <><p className="error">{error}</p><div className="actions"><button className="btn" onClick={load}>{t.retry}</button></div></>
        : list === null ? <Empty text={t.loading} />
        : !list.length ? <Empty text={t.no_app_schedules} />
        : list.map((s) => (
          <div key={s.schedule_id} className="row line">
            <div className="grow">
              <div>{s.scene_name || s.devices.join(", ") || s.schedule_id}{!s.from_app && <span className="muted"> · {t.made_here}</span>}{!s.activated && <span className="muted"> · {t.paused}</span>}</div>
              <div className="muted">
                {s.scheduled_days.length === 7 ? "" : `${s.scheduled_days.map((d) => t.weekdays[d]).join(", ")} · `}
                {fmt(t.astro_window, { a: offset(s.sunset_offset), b: offset(s.sunrise_offset) })}
                {s.night_reduction?.start_time && ` · ${fmt(t.night_window, { a: s.night_reduction.start_time, b: s.night_reduction.end_time ?? "?" })}`}
                {s.night_reduction?.weekend_start_time && ` · ${fmt(t.night_weekend, { a: s.night_reduction.weekend_start_time, b: s.night_reduction.weekend_end_time ?? "?" })}`}
                {s.fade_time ? ` · ${fmt(t.fade_s, { n: s.fade_time })}` : ""}
              </div>
              {s.devices.length > 0 && <div className="muted">{s.devices.join(", ")}</div>}
            </div>
          </div>
        ))}
    </Card>
  );
}

type Schedule = { id: number; name: string; days: number[]; time: string; scene: number; fade: number };
const EMPTY_SCHEDULE = { name: "", days: [] as number[], time: "07:00", scene: "", fade: "0" };

function Schedules({ hass }: Ctx) {
  const t = useT();
  // null until loaded; a failed load offers Retry rather than an add form with no scene list.
  const [list, setList] = useState<Schedule[] | null>(null);
  const [scenes, setScenes] = useState<{ index: number; name: string }[]>([]);
  const [loadError, setLoadError] = useState("");
  const [form, setForm] = useState(EMPTY_SCHEDULE);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = () => {
    setLoadError("");
    hass.callWS({ type: "plejd_panel/schedules/list" })
      .then((r: any) => { setList(r.schedules || []); setScenes(r.scenes || []); })
      .catch((e: any) => setLoadError(fmt(t.schedules_load_failed, { error: errMsg(e) })));
  };
  useEffect(load, []);

  const run = async (msg: Record<string, any>, after?: () => void) => {
    setBusy(true); setError(""); setNotice("");
    try {
      const r = await hass.callWS(msg);
      setList(r.schedules || []);
      // Saved, but the entry didn't reload: the on-device event may not match yet, so say so.
      setNotice(r.reload_failed || (after ? t.saved : ""));
      after?.();
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  };
  const add = () => {
    let payload;
    try { payload = buildSchedule(form, t); } catch (e) { setError(errMsg(e)); setNotice(""); return; }
    run({ type: "plejd_panel/schedules/add", ...payload }, () => setForm(EMPTY_SCHEDULE));
  };
  const sceneName = (i: number) => scenes.find((s) => s.index === i)?.name || fmt(t.scene_n, { n: i });
  const set = (patch: Partial<typeof form>) => setForm({ ...form, ...patch });

  return (
    <Card title={t.schedules} wide info={t.schedules_lead}>
      {list === null ? (
        loadError ? <><p className="error">{loadError}</p><div className="actions"><button className="btn" onClick={load}>{t.retry}</button></div></> : <Empty text={t.loading} />
      ) : (
        <>
          {list.map((s) => (
            <div key={s.id} className="row line">
              <div className="grow">
                <div>{s.name}</div>
                <div className="muted">{s.days?.length ? s.days.map((d) => t.weekdays[d]).join(", ") : "—"} · {s.time} · {sceneName(s.scene)}{s.fade ? ` · ${fmt(t.fade_s, { n: s.fade })}` : ""}</div>
              </div>
              <button className="btn danger" disabled={busy} onClick={() => run({ type: "plejd_panel/schedules/delete", schedule_id: s.id })}>{t.delete}</button>
            </div>
          ))}
          {!list.length && <Empty text={t.no_schedules} />}
          <div className="form">
            <h3>{t.add_schedule_title}</h3>
            <div className="fields">
              <label className="f"><span>{t.name}</span><input value={form.name} placeholder={t.name_placeholder} onChange={(e) => set({ name: e.target.value })} /></label>
              <label className="f"><span>{t.scene}</span>
                <select value={form.scene} onChange={(e) => set({ scene: e.target.value })}>
                  <option value="">{t.select_scene}</option>
                  {scenes.map((s) => <option key={s.index} value={s.index}>{s.name}</option>)}
                </select>
              </label>
              <label className="f"><span>{t.time}</span><input type="time" value={form.time} onChange={(e) => set({ time: e.target.value })} /></label>
              <label className="f"><span>{t.fade_optional}</span><input type="number" min={0} value={form.fade} onChange={(e) => set({ fade: e.target.value })} /></label>
            </div>
            <span className="label" style={{ marginTop: 10 }}>{t.days}</span>
            <div className="checks">
              {t.weekdays.map((label, i) => (
                <label key={i}><input type="checkbox" checked={form.days.includes(i)}
                  onChange={(e) => set({ days: e.target.checked ? [...form.days, i] : form.days.filter((d) => d !== i) })} />{label}</label>
              ))}
            </div>
            {error ? <p className="error">{error}</p> : notice && <p className="notice">{notice}</p>}
            <div className="actions"><button className="btn" disabled={busy} onClick={add}>{busy ? t.saving : t.add_schedule}</button></div>
          </div>
        </>
      )}
    </Card>
  );
}

type DeviceTriggers = { triggers: Trigger[]; kind: string };
const EMPTY_BINDING: BindingForm = { target: "", device: "", up: "", down: "", stop: "", presses: [] };
const EMPTY_PRESS: PressRow = { trigger: "", type: "", entity_id: "", domain: "", service: "", data: "" };

function Bindings({ hass, reg }: RegCtx) {
  const t = useT();
  // null until loaded. Saving sends the full list as a replacement, so never save from a failed load.
  const [list, setList] = useState<any[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const [triggers, setTriggers] = useState<Record<string, DeviceTriggers>>({}); // only successful loads are cached
  const [form, setForm] = useState<BindingForm>(EMPTY_BINDING);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = () => {
    setLoadError("");
    hass.callWS({ type: "plejd_panel/dim_bindings/list" })
      .then((r: any) => setList(r.bindings || []))
      .catch((e: any) => setLoadError(fmt(t.bindings_load_failed, { error: errMsg(e) })));
  };
  useEffect(load, []);

  const pickDevice = async (device: string) => {
    // A trigger index only means something for the previously selected device's list.
    setForm({ ...form, device, up: "", down: "", stop: "", presses: form.presses.map((p) => ({ ...p, trigger: "" })) });
    setError(""); setNotice("");
    if (!device || triggers[device]) return;
    try {
      const r = await hass.callWS({ type: "plejd_panel/device_triggers", device_id: device });
      setTriggers((cur) => ({ ...cur, [device]: { triggers: r.triggers || [], kind: r.device_kind || "remote" } }));
    } catch (e) {
      setError(fmt(t.triggers_load_failed, { error: errMsg(e) }));
    }
  };
  const save = async (bindings: any[], resetForm: boolean) => {
    setBusy(true); setError(""); setNotice("");
    try {
      const r = await hass.callWS({ type: "plejd_panel/dim_bindings/save", bindings });
      setList(r.bindings || []);
      setNotice(t.saved);
      if (resetForm) setForm(EMPTY_BINDING); // a delete must not wipe an in-progress add
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  };
  const add = () => {
    try {
      save([...list!, buildBinding(form, triggers[form.device]?.triggers || [], t)], true);
    } catch (e) {
      setError(errMsg(e)); setNotice("");
    }
  };

  const areaName = (id: string) => reg.areas[id]?.name || id;
  const entityName = (id: string) => hass.states[id]?.attributes.friendly_name || id;
  const targetName = (b: any) => {
    const tg = b.targets || {};
    const names = [
      ...[].concat(tg.entity_id || []).map(entityName),
      ...[].concat(tg.area_id || []).map(areaName),
      ...[].concat(tg.device_id || []).map((id: string) => deviceName(reg, id)),
    ];
    return names.length ? names.join(", ") : "—";
  };
  const summary = (b: any) => {
    const dirs: Record<string, string> = { up: t.sum_up, down: t.sum_down, stop: t.sum_stop };
    const parts = [["up", "down", "stop"].filter((k) => b[k]).map((k) => dirs[k]).join(" / ")].filter(Boolean);
    const n = (b.presses || []).length;
    if (n) parts.push(n === 1 ? t.press_count_one : fmt(t.press_count, { n }));
    const remote = (b.up || b.down || b.stop || b.presses?.[0]?.trigger)?.device_id;
    return `${remote ? deviceName(reg, remote) : "—"} · ${parts.join(", ") || "—"}`;
  };

  const lights = (Object.values(hass.states) as St[]).filter((s) => s.entity_id.startsWith("light."))
    .map((s) => ({ id: s.entity_id, name: nameOf(s) })).sort(byName);
  const areas = Object.values(reg.areas).map((a: any) => ({ id: a.area_id, name: a.name || a.area_id })).sort(byName);
  const devices = Object.values(reg.devices).map((d: any) => ({ id: d.id, name: d.name_by_user || d.name })).filter((d) => d.name).sort(byName);
  const allScenes = (Object.values(hass.states) as St[]).filter((s) => s.entity_id.startsWith("scene."))
    .map((s) => ({ id: s.entity_id, name: nameOf(s) })).sort(byName);
  const dev = triggers[form.device];
  const kind = dev?.kind || "remote";
  const triggerOptions = (
    <><option value="">{t.none_opt}</option>{(dev?.triggers || []).map((tr, i) => <option key={i} value={i}>{triggerLabel(tr, t)}</option>)}</>
  );
  const pressLabels: Record<string, string> = { toggle: t.press_toggle, on: t.press_on, off: t.press_off, scene: t.press_scene, service: t.press_service };
  const setPress = (i: number, patch: Partial<PressRow>) =>
    setForm({ ...form, presses: form.presses.map((p, j) => (j === i ? { ...p, ...patch } : p)) });

  return (
    <Card title={t.bindings} wide info={t.bindings_lead}>
      {list === null ? (
        loadError ? <><p className="error">{loadError}</p><div className="actions"><button className="btn" onClick={load}>{t.retry}</button></div></> : <Empty text={t.loading} />
      ) : (
        <>
          {list.map((b) => (
            <div key={b.id} className="row line">
              <div className="grow"><div>{targetName(b)}</div><div className="muted">{summary(b)}</div></div>
              <button className="btn danger" disabled={busy} onClick={() => save(list.filter((x) => String(x.id) !== String(b.id)), false)}>{t.delete}</button>
            </div>
          ))}
          {!list.length && <Empty text={t.no_bindings} />}
          <div className="form">
            <h3>{t.add_binding_title}</h3>
            <div className="fields">
              <label className="f"><span>{t.light_or_room}</span>
                <select value={form.target} onChange={(e) => setForm({ ...form, target: e.target.value })}>
                  <option value="">{t.select_target}</option>
                  <optgroup label={t.lights}>{lights.map((l) => <option key={l.id} value={`light:${l.id}`}>{l.name}</option>)}</optgroup>
                  <optgroup label={t.rooms}>{areas.map((a) => <option key={a.id} value={`area:${a.id}`}>{a.name}</option>)}</optgroup>
                </select>
              </label>
              <label className="f"><span>{t.remote}</span>
                <select value={form.device} onChange={(e) => pickDevice(e.target.value)}>
                  <option value="">{t.select_remote}</option>
                  {devices.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
                </select>
              </label>
            </div>
            {form.device && (
              <>
                {kind === "remote" ? (
                  <div className="fields">
                    <label className="f"><span>{t.dim_up}</span><select value={form.up} onChange={(e) => setForm({ ...form, up: e.target.value })}>{triggerOptions}</select></label>
                    <label className="f"><span>{t.dim_down}</span><select value={form.down} onChange={(e) => setForm({ ...form, down: e.target.value })}>{triggerOptions}</select></label>
                    <label className="f"><span>{t.release}</span><select value={form.stop} onChange={(e) => setForm({ ...form, stop: e.target.value })}>{triggerOptions}</select></label>
                  </div>
                ) : (
                  <p className="muted">{kind === "door_window" ? t.sensor_door : t.sensor_motion}</p>
                )}
                {dev && !dev.triggers.length && <p className="muted">{t.no_triggers}</p>}
                <div className="line" style={{ marginTop: 14 }}>
                  <span className="label grow" style={{ margin: 0 }}>{t.press_actions}</span>
                  <button className="btn" onClick={() => setForm({ ...form, presses: [...form.presses, EMPTY_PRESS] })}>{t.add_press}</button>
                </div>
                {form.presses.map((p, i) => (
                  <div key={i} className="box">
                    <div className="fields press" style={{ marginTop: 0 }}>
                      <label className="f"><span>{t.trigger}</span><select value={p.trigger} onChange={(e) => setPress(i, { trigger: e.target.value })}>{triggerOptions}</select></label>
                      <label className="f"><span>{t.action}</span>
                        <select value={p.type} onChange={(e) => setPress(i, { type: e.target.value })}>
                          <option value="">{t.select_action}</option>
                          {PRESS_ACTIONS.map((a) => <option key={a} value={a}>{pressLabels[a]}</option>)}
                        </select>
                      </label>
                      <button className="btn danger" aria-label={t.remove_press} onClick={() => setForm({ ...form, presses: form.presses.filter((_, j) => j !== i) })}>✕</button>
                    </div>
                    {p.type === "scene" && (
                      <label className="f" style={{ marginTop: 8 }}><span>{t.scene}</span>
                        <select value={p.entity_id} onChange={(e) => setPress(i, { entity_id: e.target.value })}>
                          <option value="">{t.select_scene}</option>
                          {allScenes.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
                        </select>
                      </label>
                    )}
                    {p.type === "service" && (
                      <>
                        <div className="fields">
                          <label className="f"><span>{t.domain}</span><input value={p.domain} placeholder="light" onChange={(e) => setPress(i, { domain: e.target.value })} /></label>
                          <label className="f"><span>{t.service}</span><input value={p.service} placeholder="turn_on" onChange={(e) => setPress(i, { service: e.target.value })} /></label>
                        </div>
                        <label className="f" style={{ marginTop: 8 }}><span>{t.data_json}</span><textarea value={p.data} onChange={(e) => setPress(i, { data: e.target.value })} /></label>
                      </>
                    )}
                  </div>
                ))}
                {!form.presses.length && <p className="muted">{t.no_presses}</p>}
              </>
            )}
            {error ? <p className="error">{error}</p> : notice && <p className="notice">{notice}</p>}
            <div className="actions"><button className="btn" disabled={busy} onClick={add}>{busy ? t.saving : t.add_binding}</button></div>
          </div>
        </>
      )}
    </Card>
  );
}

// ── settings ────────────────────────────────────────────────────────────────

type SettingsData = { transport: string; has_gateway: boolean; holiday_lights: string[]; holiday_window_start: string; holiday_window_end: string; sync_areas: boolean };

function Settings({ hass }: Ctx) {
  const t = useT();
  const [saved, setSaved] = useState<SettingsData | null>(null);
  const [draft, setDraft] = useState<SettingsData | null>(null);
  const [loadError, setLoadError] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = () => {
    setLoadError("");
    hass.callWS({ type: "plejd_panel/settings/get" })
      .then((r: SettingsData) => { setSaved(r); setDraft(r); })
      .catch((e: any) => setLoadError(fmt(t.settings_load_failed, { error: errMsg(e) })));
  };
  useEffect(load, []);

  if (!draft || !saved) {
    return (
      <Card title={t.settings}>
        {loadError ? <><p className="error">{loadError}</p><div className="actions"><button className="btn" onClick={load}>{t.retry}</button></div></> : <Empty text={t.loading} />}
      </Card>
    );
  }
  const set = (patch: Partial<SettingsData>) => { setDraft({ ...draft, ...patch }); setNotice(""); };
  const dirty = JSON.stringify(draft) !== JSON.stringify(saved);
  const save = async () => {
    setBusy(true); setError(""); setNotice("");
    try {
      const { transport, holiday_lights, holiday_window_start, holiday_window_end, sync_areas } = draft;
      const r = await hass.callWS({ type: "plejd_panel/settings/set", transport, holiday_lights, holiday_window_start, holiday_window_end, sync_areas });
      setNotice(r.reload_failed || t.saved);
      load();
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  };
  // Holiday mode can drive any HA light, not just Plejd ones; none picked = every Plejd light.
  const lights = (Object.values(hass.states) as St[]).filter((s) => s.entity_id.startsWith("light.")).sort((a, b) => nameOf(a).localeCompare(nameOf(b)));
  const toggleLight = (id: string, on: boolean) =>
    set({ holiday_lights: on ? [...draft.holiday_lights, id] : draft.holiday_lights.filter((l) => l !== id) });

  return (
    <Card title={t.settings}>
      {draft.has_gateway && (
        <>
          <h3>{t.communication}</h3>
          <label className="f"><span>{t.send_via}</span>
            <select value={draft.transport} onChange={(e) => set({ transport: e.target.value })}>
              {TRANSPORTS.map((v) => <option key={v} value={v}>{t[`transport_${v}`]}</option>)}
            </select>
          </label>
          <div className="form" />
        </>
      )}
      <H3 title={t.areas} info={t.areas_lead} />
      <div className="checks col">
        <label><input type="checkbox" checked={draft.sync_areas} onChange={(e) => set({ sync_areas: e.target.checked })} />{t.sync_areas}</label>
      </div>
      <H3 title={t.holiday} info={t.holiday_lead} />
      <div className="fields">
        <label className="f"><span>{t.window_start}</span><input type="time" value={draft.holiday_window_start} onChange={(e) => set({ holiday_window_start: e.target.value })} /></label>
        <label className="f"><span>{t.window_end}</span><input type="time" value={draft.holiday_window_end} onChange={(e) => set({ holiday_window_end: e.target.value })} /></label>
      </div>
      <span className="label" style={{ marginTop: 10 }}>{t.lights}</span>
      <div className="checks col">
        {lights.map((s) => (
          <label key={s.entity_id}><input type="checkbox" checked={draft.holiday_lights.includes(s.entity_id)}
            onChange={(e) => toggleLight(s.entity_id, e.target.checked)} />{nameOf(s)}</label>
        ))}
        {!lights.length && <Empty text={t.no_lights} />}
      </div>
      {error ? <p className="error">{error}</p> : notice && <p className="notice">{notice}</p>}
      <div className="actions"><button className="btn" disabled={busy || !dirty} onClick={save}>{busy ? t.saving : t.save}</button></div>
    </Card>
  );
}

type NewDevice = { address: string; name: string; rssi: number; hardware_id: string; model: string; firmware_build_time: number };

function AddDevice({ hass }: Ctx) {
  const t = useT();
  const [scan, setScan] = useState<{ bluetooth: boolean; devices: NewDevice[]; room_categories: string[] } | null>(null);
  const [picked, setPicked] = useState<NewDevice | null>(null);
  const [name, setName] = useState("");
  const [room, setRoom] = useState("");
  const [category, setCategory] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const rescan = () => {
    setError(""); setNotice(""); setPicked(null);
    hass.callWS({ type: "plejd_panel/devices/scan" }).then(setScan).catch((e: any) => setError(errMsg(e)));
  };
  const add = async () => {
    if (!picked) return;
    if (!name.trim()) { setError(t.enter_name); return; }
    setBusy(true); setError(""); setNotice("");
    try {
      await hass.callService("plejd_panel", "add_device", {
        device_address: picked.address,
        name: name.trim(),
        hardware_id: picked.hardware_id,
        firmware_build_time: picked.firmware_build_time,
        ...(room.trim() ? { room_title: room.trim() } : {}),
        ...(category ? { room_category: category } : {}),
      });
      setNotice(fmt(t.device_added, { name: name.trim() }));
      setPicked(null); setName(""); setRoom(""); setCategory(""); setScan(null);
    } catch (e) {
      setError(fmt(t.add_failed, { error: errMsg(e) }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title={t.add_device} info={t.add_device_lead}>
      {scan && !scan.bluetooth && <p className="error">{t.no_bluetooth}</p>}
      {scan?.bluetooth && !scan.devices.length && <p className="muted">{t.no_new_devices}</p>}
      {scan?.devices.map((d) => (
        <label key={d.address} className="row line click">
          <input type="radio" name="new-device" checked={picked?.address === d.address} onChange={() => { setPicked(d); setName(d.name || d.model); }} />
          <span className="grow">{d.model}<div className="muted">{d.address} · RSSI {d.rssi}</div></span>
        </label>
      ))}
      {picked && (
        <div className="fields">
          <label className="f"><span>{t.name}</span><input value={name} onChange={(e) => setName(e.target.value)} /></label>
          <label className="f"><span>{t.new_room}</span><input value={room} onChange={(e) => setRoom(e.target.value)} /></label>
          <label className="f"><span>{t.room_category}</span>
            <select value={category} onChange={(e) => setCategory(e.target.value)}>
              <option value="">{t.default_opt}</option>
              {scan!.room_categories.map((c) => <option key={c} value={c}>{t.categories[c] ?? c}</option>)}
            </select>
          </label>
        </div>
      )}
      {error ? <p className="error">{error}</p> : notice && <p className="notice">{notice}</p>}
      <div className="actions">
        <button className={`btn ${picked ? "ghost" : ""}`} disabled={busy} onClick={rescan}>{scan ? t.scan_again : t.scan}</button>
        {picked && <button className="btn" disabled={busy} onClick={add}>{busy ? t.adding : t.add_device_btn}</button>}
      </div>
    </Card>
  );
}

function Language({ lang, setLang, theme, setTheme }: {
  lang: string | null; setLang: (x: string | null) => void; theme: Theme; setTheme: (x: Theme) => void;
}) {
  const t = useT();
  const label = { auto: t.theme_auto, light: `☀️ ${t.theme_light}`, dark: `🌙 ${t.theme_dark}` };
  return (
    <Card title={t.appearance}>
      <label className="f"><span>{t.language}</span>
        <select value={lang ?? ""} onChange={(e) => setLang(e.target.value || null)}>
          <option value="">{t.lang_auto}</option>
          {Object.entries(LANGS).map(([code, [, name]]) => <option key={code} value={code}>{name}</option>)}
        </select>
      </label>
      <span className="label theme-label">{t.theme}</span>
      <div className="seg theme-seg" role="radiogroup" aria-label={t.theme}>
        {(["auto", "light", "dark"] as const).map((x) => (
          <button key={x} role="radio" aria-checked={theme === x} className={theme === x ? "on" : ""} onClick={() => setTheme(x)}>{label[x]}</button>
        ))}
      </div>
    </Card>
  );
}

type LogEntry = {
  t: string; type?: "state" | "dim" | "alarm"; entity_id: string; name: string; room?: string; state: string;
  brightness?: number; from?: number; to?: number; source: LogSource;
  mesh?: number; // how many mesh messages plejd_panel saved with an "Outside Home Assistant" row
  t_seen?: string; // when the lamp itself reported, if the row shows its cause's time
};
// The page of pyplejd-ble-log (https://github.com/Phiplex/pyplejd-ble-log), if it is installed.
const BLE_LOG_PAGE = "pyplejd-ble-log";
type LogSource = { kind: string; name?: string; trigger?: string; system?: string; value?: string; cause?: LogSource };
// One mesh message as plejd_panel describes it. fields: [hex, meaning, note drawn under it?]
type MeshMessage = { offset: number; hex: string; text: string; mine: boolean; fields: string[][]; bits: string[] };

// The byte drawing: each byte group with a line down to its meaning, or a plain list if that is wider than `room`.
function byteTree(fields: string[][], room: number) {
  const at: number[] = [];
  let col = 0;
  for (const [hex] of fields) { at.push(col); col += hex.length + 3; }
  const bars = (n: number) => { let line = ""; for (let i = 0; i < n; i++) line = line.padEnd(at[i]) + "|"; return line; };
  const lines = [fields.map(([hex]) => hex).join("   "), bars(fields.length)];
  for (let i = fields.length - 1; i >= 0; i--) {
    lines.push((bars(i).padEnd(at[i]) + "+").padEnd(col, "-") + " " + fields[i][1]);
    if (fields[i][2]) lines.push(bars(i).padEnd(at[i] + 2) + fields[i][2]);
  }
  if (Math.max(...lines.map((line) => line.length)) > room) {
    const w = Math.max(...fields.map(([hex]) => hex.length));
    return fields.map(([hex, meaning, note]) => `${hex.padEnd(w)}  ${meaning}` + (note ? `\n${" ".repeat(w + 2)}${note}` : "")).join("\n");
  }
  return lines.join("\n");
}
const LOG_RANGES = { today: 0, "24h": 1, "7d": 7, "30d": 30 } as const;
type LogRange = keyof typeof LOG_RANGES;
// Source kinds grouped the way people think about them, for the source filter.
const SOURCE_GROUPS: Record<string, string[]> = {
  ha: ["user"], auto: ["automation", "script"], app: ["plejd_room", "plejd_device"], switch: ["plejd_input"],
  motion: ["plejd_motion", "plejd_nomotion", "trigger_motion", "trigger_nomotion"],
  trigger: ["trigger_light_level", "trigger_wind", "trigger_other", "trigger_timer"],
  scene: ["plejd_scene", "plejd_schedule"], alarm: ["alarm"], ext: ["external"],
};
// The Log's filters are remembered in the browser until changed (or reset).
const LOG_FILTERS = "plejd_panel.log_filters";
type LogFilters = { range: LogRange; query: string; types: { state: boolean; dim: boolean; alarm: boolean }; group: string; room: string;
  between: { on: boolean; from: string; to: string } };
const LOG_DEFAULTS: LogFilters = { range: "24h", query: "", types: { state: true, dim: true, alarm: true }, group: "", room: "",
  between: { on: false, from: "23:00", to: "06:00" } };
function savedLogFilters(): LogFilters {
  const f: LogFilters = structuredClone(LOG_DEFAULTS);
  try {
    const s = JSON.parse(localStorage.getItem(LOG_FILTERS) || "{}");
    if (s.range in LOG_RANGES) f.range = s.range;
    if (typeof s.query === "string") f.query = s.query;
    for (const k of ["state", "dim", "alarm"] as const) if (typeof s.types?.[k] === "boolean") f.types[k] = s.types[k];
    if (s.group === "" || s.group in SOURCE_GROUPS) f.group = s.group;
    if (typeof s.room === "string") f.room = s.room;
    if (typeof s.between?.on === "boolean") f.between.on = s.between.on;
    for (const k of ["from", "to"] as const) if (/^\d\d:\d\d$/.test(s.between?.[k] ?? "")) f.between[k] = s.between[k];
  } catch { /* no storage, or not readable: start with the defaults */ }
  return f;
}
const typeOf = (e: LogEntry) => e.type ?? (e.entity_id.startsWith("alarm_control_panel.") ? "alarm" : "state");

function ActivityLog({ hass }: Ctx) {
  const t = useT();
  const [entries, setEntries] = useState<LogEntry[] | null>(null);
  const [more, setMore] = useState(false);
  const [error, setError] = useState("");
  const [saved] = useState(savedLogFilters);
  const [range, setRange] = useState<LogRange>(saved.range);
  const [extraDays, setExtraDays] = useState(0); // "load earlier" adds a day at a time, up to the 30 kept
  const [query, setQuery] = useState(saved.query);
  const [types, setTypes] = useState(saved.types);
  const [group, setGroup] = useState(saved.group);
  const [room, setRoom] = useState(saved.room);
  const [between, setBetween] = useState(saved.between);
  useEffect(() => {
    try { localStorage.setItem(LOG_FILTERS, JSON.stringify({ range, query, types, group, room, between })); } catch { /* private mode */ }
  }, [range, query, types, group, room, between]);
  const resetFilters = () => {
    const d = structuredClone(LOG_DEFAULTS);
    setRange(d.range); setExtraDays(0); setQuery(d.query); setTypes(d.types); setGroup(d.group); setRoom(d.room); setBetween(d.between);
  };
  // The 24h/today cutoffs move with the clock, so re-render each minute even when no light changes.
  const [tick, setTick] = useState(0);
  // An "Outside Home Assistant" row opens to show its mesh messages; a message opens to show its bytes.
  const [openRow, setOpenRow] = useState<string | null>(null);
  const [mesh, setMesh] = useState<Record<string, MeshMessage[] | string>>({});
  const [openByte, setOpenByte] = useState<string | null>(null);
  const [treeWidth, setTreeWidth] = useState(80); // characters of the byte drawing that fit
  const pickBytes = (row: HTMLElement, key: string) => {
    // the row, less the indent and padding, at about 7.1 px per character
    setTreeWidth(Math.floor((row.clientWidth - 86) / 7.1));
    setOpenByte(openByte === key ? null : key);
  };
  // Opens the Plejd BLE log at the time around the lamp's own report, with all messages of that time.
  const openBleLog = (e: LogEntry) => {
    const at = Date.parse(e.t_seen ?? e.t) / 1000;
    const about = `${e.name}${e.room ? ` · ${e.room}` : ""}, ${e.state}`;
    history.pushState(null, "", `/${BLE_LOG_PAGE}?at=${at}&about=${encodeURIComponent(about)}`);
    window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
  };
  const toggleRow = (e: LogEntry) => {
    const key = `${e.t}|${e.entity_id}`;
    setOpenRow(openRow === key ? null : key);
    if (openRow !== key) hass.callWS({ type: "plejd_panel/activity/mesh", t: e.t, entity_id: e.entity_id })
      .then((r: any) => setMesh((m) => ({ ...m, [key]: r.messages })))
      .catch((err: any) => setMesh((m) => ({ ...m, [key]: errMsg(err) })));
  };
  useEffect(() => {
    const id = window.setInterval(() => setTick((n) => n + 1), 60e3);
    return () => clearInterval(id);
  }, []);

  // Refresh whenever a tracked entity changes (on/off, brightness, alarm); the integration has logged it by then.
  const key = (Object.values(hass.states) as St[])
    .filter((s) => s.entity_id.startsWith("alarm_control_panel.") || (["light", "switch"].some((d) => s.entity_id.startsWith(`${d}.`)) && isPlejd(hass, s)))
    .map((s) => `${s.entity_id}:${s.state}:${s.attributes.brightness ?? ""}`).join("|");
  const start = (() => {
    // 24h is elapsed time (a DST night has 23 or 25 hours); today/7d/30d are calendar days
    const d = range === "24h" ? new Date(Date.now() - 24 * 3600e3) : new Date();
    if (range === "today") d.setHours(0, 0, 0, 0);
    else if (range !== "24h") d.setDate(d.getDate() - LOG_RANGES[range]);
    d.setDate(d.getDate() - extraDays);
    return d;
  })();
  const startKey = start.toISOString().slice(0, 13);
  useEffect(() => {
    let cancelled = false;
    let timer = 0;
    // Retried like the room loader: during a reload the log isn't back yet (not_loaded) for a moment.
    const load = () => hass.callWS({ type: "plejd_panel/activity/list", start: start.toISOString(), limit: 50000 })
      .then((r: any) => { if (!cancelled) { setEntries(r.entries); setMore(Boolean(r.oldest) && new Date(r.oldest) < start); setError(""); } })
      .catch((e: any) => { if (!cancelled) { setError(errMsg(e)); timer = window.setTimeout(load, 5000); } });
    load();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [key, startKey, tick]);

  const locale = t.lang === "nb" ? "nb-NO" : t.lang;
  // HA's own 12/24-hour setting wins over the language's default ("language" = follow the language).
  const tf = hass.locale?.time_format;
  const hourCycle = tf === "24" ? { hourCycle: "h23" as const } : tf === "12" ? { hourCycle: "h12" as const } : {};
  const sourceLabel = (src: LogSource): string => {
    const templates: Record<string, string> = {
      user: t.src_user, automation: t.src_automation, script: t.src_script, plejd_room: t.src_plejd_room,
      plejd_device: t.src_plejd_device, plejd_input: t.src_plejd_input, alarm: t.src_alarm,
      plejd_scene: t.src_plejd_scene, plejd_schedule: t.src_plejd_schedule, plejd_motion: t.src_plejd_motion,
      plejd_nomotion: t.src_plejd_nomotion, trigger_motion: t.src_plejd_motion, trigger_nomotion: t.src_plejd_nomotion,
      trigger_light_level: t.src_trigger_light, trigger_wind: t.src_trigger_wind, trigger_other: t.src_trigger_other,
      trigger_timer: t.src_trigger_timer,
    };
    // a trigger names its system and value; a Plejd motion sensor is "Plejd <name>" unless the source says otherwise
    const name = src.kind.startsWith("trigger_") ? [src.system, src.name].filter(Boolean).join(" ") + (src.value ? `, ${src.value}` : "")
      : src.kind === "plejd_motion" || src.kind === "plejd_nomotion" ? `${src.system ?? "Plejd"} ${src.name ?? ""}` : src.name ?? "";
    const text = fmt(templates[src.kind] ?? t.src_external, { name });
    const withTrigger = src.trigger ? `${text} · ${fmt(t.log_trigger, { trigger: src.trigger })}` : text;
    return src.cause ? `${withTrigger} · ${sourceLabel(src.cause)}` : withTrigger;
  };
  const stateLabel = (e: LogEntry) => {
    const kind = typeOf(e);
    if (kind === "alarm") return t.alarm_states[e.state] ?? e.state;
    if (kind === "dim") return fmt(t.log_dimmed, { from: e.from ?? "?", to: e.to ?? "?" });
    return e.state === "on" ? (e.brightness != null ? `${t.state_on} · ${e.brightness}%` : t.state_on) : e.state === "off" ? t.state_off : e.state;
  };
  const dayLabel = (d: Date) => {
    const today = new Date(); today.setHours(0, 0, 0, 0);
    const day = new Date(d); day.setHours(0, 0, 0, 0);
    const diff = Math.round((today.getTime() - day.getTime()) / 864e5);
    return diff === 0 ? t.log_today : diff === 1 ? t.log_yesterday : d.toLocaleDateString(locale, { weekday: "long", day: "numeric", month: "long" });
  };
  const hhmm = (d: Date) => `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  const inWindow = (d: Date) => {
    const x = hhmm(d), { from, to } = between;
    return from <= to ? x >= from && x < to : x >= from || x < to;
  };

  const all = entries ?? [];
  const rooms = [...new Set(all.map((e) => e.room).filter(Boolean) as string[])].sort();
  const q = query.trim().toLowerCase();
  const shown = all.filter((e) =>
    new Date(e.t) >= start
    && types[typeOf(e)]
    && (!group || SOURCE_GROUPS[group].includes(e.source.kind) || SOURCE_GROUPS[group].includes(e.source.cause?.kind as string))
    && (!room || e.room === room)
    && (!between.on || inWindow(new Date(e.t)))
    && (!q || [e.name, e.room, sourceLabel(e.source), stateLabel(e)].some((x) => x?.toLowerCase().includes(q))));
  const days: [string, LogEntry[]][] = [];
  for (const e of shown) {
    const label = dayLabel(new Date(e.t));
    if (days.at(-1)?.[0] !== label) days.push([label, []]);
    days.at(-1)![1].push(e);
  }
  const groupLabels: Record<string, string> = {
    ha: t.srcgrp_ha, auto: t.srcgrp_auto, app: t.srcgrp_app, switch: t.srcgrp_switch,
    motion: t.srcgrp_motion, trigger: t.srcgrp_trigger, scene: t.srcgrp_scene, alarm: t.srcgrp_alarm, ext: t.srcgrp_ext,
  };
  const rangeLabels: Record<LogRange, string> = { today: t.range_today, "24h": t.range_24h, "7d": t.range_7d, "30d": t.range_30d };
  const maxExtra = Math.max(0, 30 - LOG_RANGES[range]);
  return (
    <>
      <Card title={t.log_title} wide info={t.log_lead}>
        <div className="log-filters">
          <input type="search" className="log-search" placeholder={t.log_search} aria-label={t.log_search} value={query} onChange={(e) => setQuery(e.target.value)} />
          <div className="seg" role="radiogroup" aria-label={t.log_range}>
            {(Object.keys(LOG_RANGES) as LogRange[]).map((r) => (
              <button key={r} role="radio" aria-checked={range === r} className={range === r ? "on" : ""} onClick={() => { setRange(r); setExtraDays(0); }}>{rangeLabels[r]}</button>
            ))}
          </div>
          <div className="checks" role="group" aria-label={t.log_type}>
            {([["state", t.log_onoff], ["dim", t.log_dim], ["alarm", t.log_alarm]] as const).map(([k, label]) => (
              <label key={k}><input type="checkbox" checked={types[k]} onChange={(e) => setTypes({ ...types, [k]: e.target.checked })} />{label}</label>
            ))}
          </div>
          <label className="f"><span>{t.log_source}</span>
            <select value={group} onChange={(e) => setGroup(e.target.value)}>
              <option value="">{t.log_any}</option>
              {Object.keys(SOURCE_GROUPS).map((g) => <option key={g} value={g}>{groupLabels[g]}</option>)}
            </select>
          </label>
          <label className="f"><span>{t.log_room}</span>
            <select value={room} onChange={(e) => setRoom(e.target.value)}>
              <option value="">{t.log_any}</option>
              {(room && !rooms.includes(room) ? [...rooms, room] : rooms).map((r) => <option key={r} value={r}>{r}</option>)}
            </select>
          </label>
          <div className="log-between">
            <label><input type="checkbox" checked={between.on} onChange={(e) => setBetween({ ...between, on: e.target.checked })} />{t.log_between}</label>
            <input type="time" value={between.from} disabled={!between.on} aria-label={t.nw_from} onChange={(e) => setBetween({ ...between, from: e.target.value })} />
            <span>{t.log_and}</span>
            <input type="time" value={between.to} disabled={!between.on} aria-label={t.nw_to} onChange={(e) => setBetween({ ...between, to: e.target.value })} />
          </div>
          <button type="button" className="btn ghost log-reset" onClick={resetFilters}>{t.log_reset}</button>
        </div>
        <p className="muted">{fmt(t.log_count, { n: shown.length })}</p>
        {error && <p className="error">{error}</p>}
        {entries === null && !error && <Empty text={t.loading} />}
        {entries !== null && !shown.length && <Empty text={t.log_empty} />}
        {days.map(([label, list]) => (
          <div key={label} className="log-day">
            <h3>{label}</h3>
            {list.map((e, i) => {
              const rowKey = `${e.t}|${e.entity_id}`;
              const open = Boolean(e.mesh) && openRow === rowKey;
              const found = open ? mesh[rowKey] : undefined;
              const press = (k: React.KeyboardEvent, act: () => void) => { if (k.key === "Enter" || k.key === " ") { k.preventDefault(); act(); } };
              return (
              <Fragment key={`${e.t}-${e.entity_id}-${i}`}>
              <div className={`row line log-row log-${typeOf(e)}${e.mesh ? " click" : ""}`}
                {...(e.mesh ? { role: "button", tabIndex: 0, "aria-expanded": open, onClick: () => toggleRow(e), onKeyDown: (k: React.KeyboardEvent) => press(k, () => toggleRow(e)) } : {})}>
                <span className="log-time">{new Date(e.t).toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit", second: "2-digit", ...hourCycle })}</span>
                <span className={`dot ${e.state === "on" || e.state.startsWith("armed") || e.state === "triggered" ? "on" : ""}`} />
                <span className="grow"><strong>{e.name}</strong>{e.room && <span className="muted"> · {e.room}</span>} · {stateLabel(e)}</span>
                <span className={`muted log-src src-${e.source.kind}`}>{e.mesh ? `${sourceLabel(e.source)} ${open ? "▾" : "▸"}` : sourceLabel(e.source)}</span>
              </div>
              {open && (
                <div className="log-mesh">
                  {found === undefined ? "…" : typeof found === "string" ? found : found.map((m, n) => {
                    const byteKey = `${rowKey}|${n}`;
                    const tree = byteTree(m.fields, treeWidth);
                    return (
                      <Fragment key={n}>
                        <div className={m.mine ? "mine" : ""} role="button" tabIndex={0} aria-expanded={openByte === byteKey}
                          onClick={(k) => pickBytes(k.currentTarget, byteKey)} onKeyDown={(k) => press(k, () => pickBytes(k.currentTarget as HTMLElement, byteKey))}>
                          <span className="when">{`${m.offset > 0 ? "+" : ""}${m.offset.toFixed(1)} s`}</span>
                          <span>{m.text}<code>{m.hex}</code></span>
                        </div>
                        {openByte === byteKey && (
                          <div className="bytes">
                            <pre style={{ whiteSpace: tree.includes("+-") ? "pre" : "pre-wrap" }}>{tree}</pre>
                            {m.bits.map((b, j) => <p key={j}>{b}</p>)}
                          </div>
                        )}
                      </Fragment>
                    );
                  })}
                  {Array.isArray(found) && hass.panels?.[BLE_LOG_PAGE] && (
                    <a className="to-ble" href={`/${BLE_LOG_PAGE}`} onClick={(k) => { k.preventDefault(); openBleLog(e); }}>Show in Plejd BLE log ↗</a>
                  )}
                </div>
              )}
              </Fragment>
              );
            })}
          </div>
        ))}
        {more && extraDays < maxExtra && <div className="actions"><button className="btn ghost" onClick={() => setExtraDays(extraDays + 1)}>{t.log_earlier}</button></div>}
      </Card>
      <NightWatch hass={hass} />
    </>
  );
}

type Alerts = { enabled: boolean; start: string; end: string; targets: string[]; persistent: boolean; ignore: string[]; alarm: boolean };



function NightWatch({ hass }: Ctx) {
  const t = useT();
  const [saved, setSaved] = useState<Alerts | null>(null);
  const [draft, setDraft] = useState<Alerts | null>(null);
  const [services, setServices] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  useEffect(() => {
    let cancelled = false;
    let timer = 0;
    // Retried: during a Plejd reload the settings aren't back yet (not_loaded) for a moment.
    const load = () => hass.callWS({ type: "plejd_panel/activity/alerts/get" })
      .then((r: any) => { if (!cancelled) { setSaved(r.alerts); setDraft(r.alerts); setServices(r.notify_services); setError(""); } })
      .catch((e: any) => { if (!cancelled) { setError(errMsg(e)); timer = window.setTimeout(load, 5000); } });
    load();
    return () => { cancelled = true; clearTimeout(timer); };
  }, []);
  if (!draft || !saved) return <Card title={t.nw_title} wide>{error ? <p className="error">{error}</p> : <Empty text={t.loading} />}</Card>;
  const set = (patch: Partial<Alerts>) => { setDraft({ ...draft, ...patch }); setNotice(""); };
  const dirty = JSON.stringify(draft) !== JSON.stringify(saved);
  const save = async () => {
    setBusy(true); setError(""); setNotice("");
    try {
      const r = await hass.callWS({ type: "plejd_panel/activity/alerts/set", alerts: draft });
      setSaved(r.alerts); setDraft(r.alerts); setNotice(t.saved);
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  };
  const plannedLabels: Record<string, string> = { automation: t.srcgrp_auto, script: t.srcgrp_auto, plejd_schedule: t.nw_schedules };
  const toggleIn = (list: string[], item: string, on: boolean) => (on ? [...new Set([...list, item])] : list.filter((x) => x !== item));
  return (
    <Card title={t.nw_title} wide info={t.nw_lead}>
      <label className="checks"><span><input type="checkbox" checked={draft.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> {t.nw_enabled}</span></label>
      <div className="fields">
        <label className="f"><span>{t.nw_from}</span><input type="time" value={draft.start} onChange={(e) => set({ start: e.target.value })} /></label>
        <label className="f"><span>{t.nw_to}</span><input type="time" value={draft.end} onChange={(e) => set({ end: e.target.value })} /></label>
      </div>
      <span className="label" style={{ marginTop: 10 }}>{t.nw_targets}</span>
      <div className="checks col">
        {[...services, ...saved.targets.filter((svc) => !services.includes(svc))].map((svc) => (
          <label key={svc}><input type="checkbox" checked={draft.targets.includes(svc)} onChange={(e) => set({ targets: toggleIn(draft.targets, svc, e.target.checked) })} />{svc.replace(/^mobile_app_/, "📱 ").replace(/_/g, " ")}{!services.includes(svc) && ` (${t.state_unavailable})`}</label>
        ))}
        {!services.length && <Empty text={t.nw_none} />}
        <label><input type="checkbox" checked={draft.persistent} onChange={(e) => set({ persistent: e.target.checked })} />{t.nw_persistent}</label>
      </div>
      <span className="label" style={{ marginTop: 10 }}>{t.nw_also}</span>
      <div className="checks">
        <label><input type="checkbox" checked={draft.alarm} onChange={(e) => set({ alarm: e.target.checked })} />{t.nw_alarm}</label>
        {(["automation", "plejd_schedule"] as const).map((kind) => (
          <label key={kind}><input type="checkbox" checked={!draft.ignore.includes(kind)}
            onChange={(e) => {
              const kinds = kind === "automation" ? ["automation", "script"] : [kind];
              set({ ignore: kinds.reduce((list, k) => toggleIn(list, k, !e.target.checked), draft.ignore) });
            }} />{plannedLabels[kind]}</label>
        ))}
      </div>
      {error ? <p className="error">{error}</p> : notice && <p className="notice">{notice}</p>}
      <div className="actions"><button className="btn" disabled={busy || !dirty} onClick={save}>{busy ? t.saving : t.save}</button></div>
    </Card>
  );
}
