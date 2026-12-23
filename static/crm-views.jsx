// Views for the redesign. Loaded after components.jsx.
const { useState: useStateV, useEffect: useEffectV, useRef: useRefV } = React;

/* ============================================================
   VISTA HOY — LISTA DEL DÍA
   Clean vertical list of "who to talk to today". WhatsApp-first,
   one tap to mark "Ya hablé". No filters, no jargon.
   ============================================================ */
function HoyLista({ data, done, onToggleDone, onWhatsapp, onOpen }) {
  const total = data.hoy.length;
  const hechos = data.hoy.filter((p) => done[p.id]).length;
  const pct = total ? Math.round((hechos / total) * 100) : 0;
  const pendientes = data.hoy.filter((p) => !done[p.id]);
  const completados = data.hoy.filter((p) => done[p.id]);
  // Birthday people first among pending — a warm, concrete reason to reach out.
  const ordenarPend = [...pendientes].sort((a, b) => (esCumpleHoy(b.cumple) ? 1 : 0) - (esCumpleHoy(a.cumple) ? 1 : 0));
  const ordenados = [...ordenarPend, ...completados];
  const cumpleHoy = data.hoy.filter((p) => esCumpleHoy(p.cumple) && !done[p.id]);

  return (
    <div className="fade-in">
      <div className="greeting">
        <div className="prep-chip">
          <Icon.spark /> Preparado por {data.semana.servicio} · {fechaCorta(lunesDeEstaSemana())}
        </div>
        <h1 className="hello">Buenos días, <span className="accent">{data.agente}</span></h1>
        <p className="sub">
          {hechos < total
            ? <>Esta semana revisé tus <b>{data.semana.revisados} contactos</b> y te separé <b>{total - hechos}</b> para saludar. Empezá por arriba.</>
            : <>¡Hablaste con todos los que te preparé! Tu semana está al día.</>}
        </p>
      </div>

      {data.semaforo && (
        <div className="stats-strip">
          <div className="sstrip-item sstrip-red">
            <div className="sstrip-num">{total - hechos}</div>
            <div className="sstrip-lbl">Llamar hoy</div>
          </div>
          <div className="sstrip-item sstrip-amber">
            <div className="sstrip-num">{data.semaforo.atrasados}</div>
            <div className="sstrip-lbl">Atrasados</div>
          </div>
          <div className="sstrip-item sstrip-green">
            <div className="sstrip-num">{hechos}</div>
            <div className="sstrip-lbl">Esta semana</div>
          </div>
          <div className="sstrip-item">
            <div className="sstrip-num">{data.totalContactos}</div>
            <div className="sstrip-lbl">Total</div>
          </div>
        </div>
      )}

      {cumpleHoy.length > 0 && (
        <div className="bday-banner" onClick={() => onWhatsapp({ ...cumpleHoy[0], mensaje: mensajeCumple(cumpleHoy[0].nombre) })}>
          <span className="cake"><Icon.gift /></span>
          <div className="bday-text">
            <b>Hoy cumple {cumpleHoy[0].nombre.split(" ")[0]}{cumpleHoy.length > 1 ? ` y ${cumpleHoy.length - 1} más` : ""}.</b>
            <span> Buena excusa para saludar y mantener el vínculo cálido.</span>
          </div>
          <span className="bday-go">Saludar <Icon.arrow /></span>
        </div>
      )}

      <div className="day-bar">
        <span className="count"><b>{hechos}</b> de {total} contactados</span>
        <div className="track"><div className="fill" style={{ width: pct + "%" }}></div></div>
      </div>

      <div className="person-list">
        {ordenados.map((p) => (
          <PersonCard key={p.id} p={p} done={!!done[p.id]} onToggleDone={onToggleDone} onWhatsapp={onWhatsapp} onOpen={onOpen} />
        ))}
      </div>
    </div>
  );
}

function PersonCard({ p, done, onToggleDone, onWhatsapp, onOpen }) {
  const urgente = esUrgente(p.diasSinContacto);
  const cumple = esCumpleHoy(p.cumple);
  return (
    <div className={"person-card" + (done ? " done" : "") + (cumple ? " is-bday" : "")}>
      {cumple && <div className="card-bday"><Icon.gift /> Hoy cumple años</div>}
      <div className="pc-top tap" onClick={() => onOpen && onOpen(p)}>
        <Avatar iniciales={p.iniciales} />
        <div className="pc-id">
          <p className="pc-name">{p.nombre}</p>
          <p className="pc-need">{p.necesidad}</p>
        </div>
        <StageTag etapa={p.etapa} />
      </div>

      <div className="pc-action">
        <span className="label">Hacer:</span>
        <span>{cumple ? "Saludarlo por su cumpleaños" : p.proximaAccion}</span>
      </div>

      <div className="pc-meta">
        <span className={urgente ? "warn" : ""}>{tiempoSinHablar(p.diasSinContacto)}</span>
      </div>

      <div className="pc-actions">
        <button className="btn btn-wa" onClick={() => onWhatsapp(cumple ? { ...p, mensaje: mensajeCumple(p.nombre) } : p)}>
          <Icon.wa /> {cumple ? "Saludar" : "WhatsApp"}
        </button>
        <button className={"btn btn-done" + (done ? " is-done" : "")} onClick={() => onToggleDone(p.id)}>
          <Icon.check /> {done ? "Ya hablé" : "Marcar como hablado"}
        </button>
        <button className="btn-ghost" onClick={() => onOpen && onOpen(p)}>Ver ficha</button>
      </div>
    </div>
  );
}

/* ============================================================
   VISTA HOY — MODO ENFOQUE
   One person at a time. Message already drafted. Zero decisions:
   WhatsApp â†’ "Listo, siguiente". Like a guided queue.
   ============================================================ */
function HoyEnfoque({ data, done, onToggleDone, onWhatsapp }) {
  const queue = data.hoy;
  const firstPending = queue.findIndex((p) => !done[p.id]);
  const [idx, setIdx] = useStateV(firstPending === -1 ? 0 : firstPending);
  const [toast, setToast] = useStateV(false);

  const total = queue.length;
  const hechos = queue.filter((p) => done[p.id]).length;
  const p = queue[idx];

  function flashToast(txt) {
    setToast(txt);
    setTimeout(() => setToast(false), 1600);
  }
  function avanzar() {
    if (!done[p.id]) onToggleDone(p.id);
    flashToast("Guardado");
    // go to next pending after this index
    let next = -1;
    for (let i = idx + 1; i < total; i++) { if (!done[queue[i].id]) { next = i; break; } }
    if (next === -1) for (let i = 0; i < total; i++) { if (!done[queue[i].id] && i !== idx) { next = i; break; } }
    setTimeout(() => { if (next !== -1) setIdx(next); }, 200);
  }

  if (hechos >= total) {
    return (
      <div className="focus-wrap fade-in">
        <div className="all-done">
          <div className="big"><Icon.check /></div>
          <h2>¡Listo por hoy!</h2>
          <p>Hablaste con las {total} personas de tu lista. Mañana te preparo la próxima tanda.</p>
        </div>
      </div>
    );
  }

  return (
    <div className="focus-wrap fade-in">
      <div className="focus-progress">
        <span className="label">Persona {hechos + 1} de {total}</span>
        <div className="track"><div className="fill" style={{ width: ((hechos / total) * 100) + "%" }}></div></div>
        <span className="label">{total - hechos} por hablar</span>
      </div>

      <div className="focus-card" key={p.id}>
        <Avatar iniciales={p.iniciales} />
        <h2 className="fc-name">{p.nombre}</h2>
        <p className="fc-meta">{tiempoSinHablar(p.diasSinContacto)} · <StageTagInline etapa={p.etapa} /></p>

        <div className="fc-context">
          {p.contexto.map((c, i) => <span className="chip" key={i}>{c}</span>)}
        </div>

        <div className="fc-block">
          <div className="blabel"><Icon.target /> Qué querés lograr</div>
          <div className="fc-action-text">{p.proximaAccion}</div>
        </div>

        <div className="fc-block">
          <div className="blabel"><Icon.wa /> Mensaje listo para enviar</div>
          <div className="fc-msg">{p.mensaje}</div>
        </div>

        <div className="fc-cta">
          <button className="btn btn-wa" onClick={() => onWhatsapp(p)}>
            <Icon.wa /> Abrir en WhatsApp
          </button>
        </div>

        <div className="fc-next">
          {hechos > 0 && (
            <button className="btn-back-lg" onClick={() => {
              for (let i = idx - 1; i >= 0; i--) { setIdx(i); return; }
              setIdx(Math.max(0, idx - 1));
            }}>
              <Icon.back /> Anterior
            </button>
          )}
          <button className="btn-primary-lg" onClick={avanzar}>
            Listo, siguiente <Icon.arrow />
          </button>
        </div>
      </div>

      <div className={"focus-toast" + (toast ? " show" : "")}>
        <Icon.check /> {toast || ""}
      </div>
    </div>
  );
}

function StageTagInline({ etapa }) {
  const s = STAGE[etapa] || STAGE.sin;
  return <span style={{ color: s.color, fontWeight: 700 }}>{s.label}</span>;
}

/* ============================================================
   INICIO ASISTENTE
   Warm home that tells you what to do and launches the queue.
   Maximum hand-holding for low-tech users.
   ============================================================ */
function InicioAsistente({ data, done, onEmpezar, onWhatsapp, onToggleDone, onOpen }) {
  const total = data.hoy.length;
  const hechos = data.hoy.filter((p) => done[p.id]).length;
  const calientes = data.hoy.filter((p) => p.etapa === "caliente").length;
  const urgentes = data.hoy.filter((p) => esUrgente(p.diasSinContacto)).length;
  const restantes = total - hechos;
  const cumpleHoy = data.hoy.filter((p) => esCumpleHoy(p.cumple) && !done[p.id]);

  return (
    <div className="fade-in">
      <div className="assistant-hero">
        <div className="spark"><Icon.spark /></div>
        <h1>
          {restantes > 0
            ? <>Hola {data.agente}. Esta semana te preparé <span className="accent">{restantes} personas</span> para contactar.</>
            : <>¡Buenísimo, {data.agente}! <span className="accent">Ya hablaste con todos</span> los de esta semana.</>}
        </h1>
        <p>
          {restantes > 0
            ? `Revisé tus ${data.semana.revisados} contactos uno por uno, elegí a quién conviene escribirle y te dejé el mensaje listo. Vos solo tocás \u201cEmpezar\u201d.`
            : "Disfrutá el día. El lunes vuelvo a revisar tu cartera y te armo la próxima tanda."}
        </p>
        {restantes > 0 && (
          <button className="assistant-cta" onClick={onEmpezar}>
            Empezar a contactar <Icon.arrow />
          </button>
        )}
      </div>

      <div className="assistant-stats">
        <div className="astat"><div className="n" style={{ color: "var(--caliente)" }}>{calientes}</div><div className="l">Clientes calientes</div></div>
        <div className="astat"><div className="n" style={{ color: "var(--primary)" }}>{restantes}</div><div className="l">Por contactar hoy</div></div>
        <div className="astat"><div className="n" style={{ color: "var(--media)" }}>{urgentes}</div><div className="l">Hace mucho sin hablar</div></div>
      </div>

      {cumpleHoy.length > 0 && (
        <div className="bday-banner" style={{ marginTop: "20px" }} onClick={() => onWhatsapp({ ...cumpleHoy[0], mensaje: mensajeCumple(cumpleHoy[0].nombre) })}>
          <span className="cake"><Icon.gift /></span>
          <div className="bday-text">
            <b>Hoy cumple {cumpleHoy[0].nombre.split(" ")[0]}.</b>
            <span> Un saludo a tiempo vale oro. Te dejo el mensaje listo.</span>
          </div>
          <span className="bday-go">Saludar <Icon.arrow /></span>
        </div>
      )}

      <div className="assistant-secondary">
        <p className="sec-title">Los primeros de la lista</p>
        <div className="list-rows">
          {data.hoy.slice(0, 3).map((p) => (
            <div className="lrow" key={p.id} onClick={() => onOpen && onOpen(p)}>
              <Avatar iniciales={p.iniciales} />
              <div style={{ flex: 1, minWidth: 0 }}>
                <div className="lr-name">{p.nombre}</div>
                <div className="lr-note">{p.necesidad}</div>
              </div>
              <button className="btn btn-wa" style={{ flex: "none", minWidth: 0, padding: "10px 16px" }} onClick={(e) => { e.stopPropagation(); onWhatsapp(p); }}>
                <Icon.wa /> Escribir
              </button>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

/* ============================================================
   CARTERA — lista simple con buscador. Sin kanban, sin badges.
   Lenguaje humano: "Hace 8 meses sin hablar".
   ============================================================ */
function ClasificarRapido({ contactos, onClose, onUpdate }) {
  const [stack, setStack] = useStateV(contactos);
  const [hechos, setHechos] = useStateV(0);
  const [saving, setSaving] = useStateV(false);
  const stageOrder = ["caliente", "media", "fria"];
  const EMAP = { caliente: "Caliente", media: "Media", fria: "Fria" };

  if (stack.length === 0) {
    return (
      <div className="modal-backdrop" onClick={onClose}>
        <div className="modal" onClick={(e) => e.stopPropagation()}>
          <div className="m-kicker">MT90 Tracción</div>
          <h2>¡Listo!</h2>
          <p className="aj-tip">Clasificaste {hechos} contacto{hechos === 1 ? "" : "s"}.</p>
          <div className="modal-actions">
            <button className="save" onClick={() => { if (onUpdate) onUpdate(); onClose(); }}>Cerrar</button>
          </div>
        </div>
      </div>
    );
  }

  const actual = stack[0];
  const necesidad = actual.necesidad || actual.nota || "";

  async function clasificar(k) {
    if (saving) return;
    setSaving(true);
    try {
      if (actual.id && window.CRM_API) {
        await window.CRM_API.put("/contactos/" + actual.id, { etapa: EMAP[k] });
      }
      setHechos((h) => h + 1);
      setStack((s) => s.slice(1));
    } catch (e) {
      alert("Error al guardar: " + e.message);
    }
    setSaving(false);
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="m-kicker">Clasificación rápida · {hechos} hechos{stack.length > 1 ? `, ${stack.length} quedan` : ""}</div>
        <h2>{actual.nombre}</h2>
        {necesidad && <p className="aj-tip">{necesidad}</p>}
        <div className="field">
          <label>¿Cómo está esta persona hoy?</label>
          <div className="dstage-picker">
            {stageOrder.map((k) => {
              const s = STAGE[k];
              return (
                <button type="button" key={k} disabled={saving} className="dstage-opt"
                  style={{ borderColor: s.color, color: s.color }}
                  onClick={() => clasificar(k)}>
                  <span className="dot" style={{ background: s.color }}></span>{s.label}
                </button>
              );
            })}
          </div>
        </div>
        <div className="modal-actions">
          <button className="cancel" onClick={() => setStack((s) => s.slice(1))} disabled={saving}>Saltar</button>
          <button className="cancel" onClick={() => { if (onUpdate) onUpdate(); onClose(); }}>Terminar por ahora</button>
        </div>
      </div>
    </div>
  );
}

function Cartera({ data, onOpen, onUpdate }) {
  const [q, setQ] = useStateV("");
  const [clasificando, setClasificando] = useStateV(false);
  const [filtroEtapa, setFiltroEtapa] = useStateV("todos");
  const sinClasificar = data.cartera.sin || [];
  const all = [
    ...data.cartera.caliente,
    ...data.cartera.media,
    ...data.cartera.fria,
    ...data.cartera.sin,
  ];

  const FILTROS = [
    { k: "todos",    label: "Todos" },
    { k: "caliente", label: STAGE.caliente.label, color: STAGE.caliente.color },
    { k: "media",    label: STAGE.media.label,    color: STAGE.media.color },
    { k: "fria",     label: STAGE.fria.label,     color: STAGE.fria.color },
    { k: "sin",      label: STAGE.sin.label,      color: STAGE.sin.color },
  ];
  const porEtapa = filtroEtapa === "todos" ? all : all.filter(c => c.etapa === filtroEtapa);

  const filtered = q.trim()
    ? porEtapa.filter(c =>
        (c.nombre || "").toLowerCase().includes(q.toLowerCase()) ||
        (c.nota || "").toLowerCase().includes(q.toLowerCase()) ||
        (c.necesidad || "").toLowerCase().includes(q.toLowerCase())
      )
    : porEtapa;

  return (
    <div className="fade-in">
      <div className="cartera-head">
        <div>
          <h1>Tu cartera completa</h1>
          <p>{data.totalContactos} contactos · tu día ya está en “Hoy”.</p>
        </div>
      </div>

      {sinClasificar.length > 0 && (
        <div className="mb-banner mb-media" style={{ marginBottom: 16 }}>
          <span className="mb-icon">🗂️</span>
          <span className="mb-texto">
            Tenés {sinClasificar.length} contacto{sinClasificar.length === 1 ? "" : "s"} sin clasificar — no aparecen agrupados en ningún lado hasta que les pongas una etapa.
          </span>
          <button className="camp-start" style={{ marginLeft: "auto" }} onClick={() => setClasificando(true)}>Clasificar ahora</button>
        </div>
      )}

      {clasificando && (
        <ClasificarRapido contactos={sinClasificar} onClose={() => setClasificando(false)} onUpdate={onUpdate} />
      )}

      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 14 }}>
        {FILTROS.map((f) => {
          const n = f.k === "todos" ? all.length : all.filter(c => c.etapa === f.k).length;
          if (f.k !== "todos" && n === 0) return null;
          const active = filtroEtapa === f.k;
          return (
            <button
              key={f.k}
              onClick={() => setFiltroEtapa(f.k)}
              style={{
                display: "flex", alignItems: "center", gap: 6, padding: "7px 13px", borderRadius: 999,
                border: "1.5px solid " + (active ? (f.color || "var(--primary)") : "var(--line-strong)"),
                background: active ? (f.color ? f.color + "22" : "var(--primary-soft, #FDE8E0)") : "var(--surface)",
                color: active ? (f.color || "var(--primary)") : "var(--muted)",
                fontFamily: "inherit", fontSize: "calc(13px * var(--fs-scale))", fontWeight: 600, cursor: "pointer",
              }}
            >
              {f.color && <span style={{ width: 7, height: 7, borderRadius: "50%", background: f.color, flexShrink: 0 }}></span>}
              {f.label} <span style={{ opacity: 0.7 }}>({n})</span>
            </button>
          );
        })}
      </div>

      <div style={{ marginBottom: "16px", maxWidth: "440px", position: "relative" }}>
        <span style={{ position: "absolute", left: "13px", top: "50%", transform: "translateY(-50%)", color: "var(--muted)", pointerEvents: "none", display: "flex" }}>
          <Icon.search />
        </span>
        <input
          style={{ width: "100%", padding: "11px 14px 11px 40px", border: "1.5px solid var(--line-strong)", borderRadius: "var(--radius-sm)", fontFamily: "inherit", fontSize: "calc(15px * var(--fs-scale))", background: "var(--surface)", color: "var(--ink)", outline: "none", transition: "border-color .16s" }}
          placeholder={`Buscar entre ${data.totalContactos} contactos…`}
          value={q}
          onChange={e => setQ(e.target.value)}
          onFocus={e  => { e.target.style.borderColor = "var(--primary)"; }}
          onBlur={e   => { e.target.style.borderColor = "var(--line-strong)"; }}
        />
      </div>

      <div className="list-rows">
        {filtered.map(it => {
          const urgente = esUrgente(it.dias);
          return (
            <div className="lrow" key={it.id} onClick={() => onOpen && onOpen(it)}>
              <Avatar iniciales={it.iniciales} />
              <div style={{ flex: 1, minWidth: 0 }}>
                <div className="lr-name">{it.nombre}</div>
                {(it.nota || it.necesidad) && (
                  <div className="lr-note">{it.nota || it.necesidad}</div>
                )}
              </div>
              <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: "5px", flexShrink: 0 }}>
                <StageTag etapa={it.etapa} />
                {it.dias != null && (
                  <span style={{ fontSize: "calc(12px * var(--fs-scale))", color: urgente ? "var(--caliente)" : "var(--muted-2)", fontWeight: urgente ? 600 : 400 }}>
                    {tiempoSinHablar(it.dias)}
                  </span>
                )}
              </div>
            </div>
          );
        })}
        {filtered.length === 0 && q && (
          <div style={{ padding: "48px 20px", textAlign: "center", color: "var(--muted)" }}>
            Sin resultados para “{q}”
          </div>
        )}
      </div>
    </div>
  );
}

function NuevoContacto({ onClose, onSave }) {
  const [nombre, setNombre] = useStateV("");
  const [tel, setTel] = useStateV("");
  const [cumple, setCumple] = useStateV("");
  const [necesidad, setNecesidad] = useStateV("");
  const [ante, setAnte] = useStateV("");
  const [etapa, setEtapa] = useStateV("caliente");
  const [saving, setSaving] = useStateV(false);
  const stageOrder = ["caliente", "media", "fria", "sin"];
  const EMAP = {caliente:'Caliente',media:'Media',fria:'Fria',sin:'Sin Etapa'};

  async function guardar() {
    if (!nombre.trim()) return;
    setSaving(true);
    try {
      const digits = tel.replace(/\D/g,'');
      if (window.CRM_API) {
        await window.CRM_API.post('/contactos', {
          nombre: nombre.trim(), cliente: nombre.trim(),
          telefono: tel.trim(),
          whatsapp_link: digits ? 'https://wa.me/54' + digits : '',
          necesidad: necesidad.trim(),
          antecedente: ante.trim(),
          etapa: EMAP[etapa] || 'Sin Etapa',
          fecha_cumpleanos: cumple || '',
        });
      }
      onSave(nombre.trim());
    } catch(e) { alert('Error al guardar: ' + e.message); }
    finally { setSaving(false); }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="m-kicker">MT90 Tracción</div>
        <h2>Nuevo contacto</h2>
        <div className="field">
          <label>Nombre</label>
          <input autoFocus value={nombre} onChange={(e) => setNombre(e.target.value)} placeholder="Ej: Axel" />
        </div>
        <div className="field-row">
          <div className="field">
            <label>Teléfono <span className="opt">· sin +54</span></label>
            <input value={tel} onChange={(e) => setTel(e.target.value)} placeholder="11 5926 7961" />
          </div>
          <div className="field">
            <label>Cumpleaños <span className="opt">· opcional</span></label>
            <input type="date" value={cumple} onChange={(e) => setCumple(e.target.value)} />
          </div>
        </div>
        <div className="field">
          <label>¿Qué necesita? <span className="opt">· opcional</span></label>
          <input value={necesidad} onChange={(e) => setNecesidad(e.target.value)} placeholder="Vender, comprar, alquilar…" />
        </div>
        <div className="field">
          <label>Antecedente <span className="opt">· opcional</span></label>
          <textarea rows="2" value={ante} onChange={(e) => setAnte(e.target.value)} placeholder="Cómo lo conociste · referido, radar, open house…"></textarea>
          <div className="hint">Te ayuda a recordar de dónde salió el contacto.</div>
        </div>
        <div className="field">
          <label>Etapa</label>
          <div className="dstage-picker">
            {stageOrder.map((k) => {
              const s = STAGE[k];
              const active = etapa === k;
              return (
                <button type="button" key={k} className={"dstage-opt" + (active ? " active" : "")}
                  style={active ? { borderColor: s.color, background: s.soft, color: s.color } : null}
                  onClick={() => setEtapa(k)}>
                  <span className="dot" style={{ background: s.color }}></span>{s.label}
                </button>
              );
            })}
          </div>
        </div>
        <div className="modal-actions">
          <button className="save" onClick={guardar} disabled={saving}>{saving ? 'Guardando…' : 'Guardar contacto'}</button>
          <button className="cancel" onClick={onClose}>Cancelar</button>
        </div>
      </div>
    </div>
  );
}

/* ============================================================
   LOGRO RÁPIDO — para cuando una captación/operación llega por
   fuera del CRM (ej. por teléfono) y el contacto todavía no está
   cargado. Crea el contacto y registra el hito en un solo paso,
   sin tener que buscarlo después para marcarle el logro.
   ============================================================ */
var LOGRO_TIPOS = [
  { k: 'llamada',   label: '📞 Llamada' },
  { k: 'visita',    label: '🚪 Visita' },
  { k: 'reunion',   label: '📅 Reunión' },
  { k: 'captacion', label: '🏠 Captación/operación' },
  { k: 'operacion', label: '💰 Operación grande' },
];

function LogroRapido({ onClose, onSave }) {
  const [nombre, setNombre] = useStateV("");
  const [tel, setTel] = useStateV("");
  const [tipo, setTipo] = useStateV("captacion");
  const [saving, setSaving] = useStateV(false);

  async function guardar() {
    if (!nombre.trim() || saving) return;
    setSaving(true);
    try {
      const digits = tel.replace(/\D/g, '');
      if (window.CRM_API) {
        await window.CRM_API.post('/contactos', {
          nombre: nombre.trim(), cliente: nombre.trim(),
          telefono: tel.trim(),
          whatsapp_link: digits ? 'https://wa.me/54' + digits : '',
          etapa: 'Caliente',
          tipo_logro: tipo,
        });
      }
      onSave();
    } catch (e) { alert('No se pudo registrar: ' + e.message); }
    finally { setSaving(false); }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="m-kicker">MT90 Tracción</div>
        <h2>⚡ Registrar logro rápido</h2>
        <p className="acm-form-lead">Para cuando te llega una captación u operación por fuera del CRM (por teléfono, referido, etc.) — queda registrada igual, sin tener que cargar el contacto primero.</p>
        <div className="field">
          <label>¿Con quién?</label>
          <input autoFocus value={nombre} onChange={(e) => setNombre(e.target.value)} placeholder="Nombre" />
        </div>
        <div className="field">
          <label>Teléfono <span className="opt">· opcional</span></label>
          <input value={tel} onChange={(e) => setTel(e.target.value)} placeholder="11 5926 7961" />
        </div>
        <div className="field">
          <label>¿Qué pasó?</label>
          <div className="dstage-picker">
            {LOGRO_TIPOS.map((t) => (
              <button type="button" key={t.k} className={"dstage-opt" + (tipo === t.k ? " active" : "")}
                onClick={() => setTipo(t.k)}>{t.label}</button>
            ))}
          </div>
        </div>
        <div className="modal-actions">
          <button className="save" onClick={guardar} disabled={!nombre.trim() || saving}>{saving ? 'Guardando…' : 'Registrar'}</button>
          <button className="cancel" onClick={onClose}>Cancelar</button>
        </div>
      </div>
    </div>
  );
}

/* ============================================================
   DETALLE DE CONTACTO — panel lateral
   Se abre al tocar cualquier tarjeta. Funciona con contactos de
   "Hoy" (datos completos) y de "Cartera" (datos parciales).
   ============================================================ */
function ContactoDetalle({ c, done, onToggleDone, onWhatsapp, onClose, onUpdate }) {
  const dias = c.diasSinContacto != null ? c.diasSinContacto : (c.dias != null ? c.dias : null);
  const necesidad = c.necesidad || c.nota || "";
  const [accion, setAccion] = useStateV(c.proximaAccion || "");
  const [etapa, setEtapa] = useStateV(c.etapa || "sin");
  const [respuestaTipo, setRespuestaTipo] = useStateV(c.respuestaTipo || "");
  const [respuestaNota, setRespuestaNota] = useStateV(c.respuestaNota || "");
  const [copied, setCopied] = useStateV(false);
  const [saving, setSaving] = useStateV(false);
  const [hitoMsg, setHitoMsg] = useStateV("");
  const hecho = !!(done && done[c.id]);
  const urgente = esUrgente(dias);
  const cumpleHoy = esCumpleHoy(c.cumple);
  const mensaje = cumpleHoy ? mensajeCumple(c.nombre) : c.mensaje;

  useEffectV(() => {
    function onKey(e) { if (e.key === "Escape") onClose(); }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  function copiar() {
    if (mensaje && navigator.clipboard) navigator.clipboard.writeText(mensaje).catch(() => {});
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }

  function saveEtapa(k) {
    setEtapa(k);
    if (c.id && window.CRM_API) {
      const EMAP = {caliente:'Caliente',media:'Media',fria:'Fria',sin:'Sin Etapa'};
      window.CRM_API.put('/contactos/' + c.id, {etapa: EMAP[k] || 'Sin Etapa'}).then(() => { if(onUpdate) onUpdate(); }).catch(console.error);
    }
  }

  function saveAccion() {
    if (c.id && accion !== c.proximaAccion && window.CRM_API) {
      window.CRM_API.put('/contactos/' + c.id, {proxima_accion: accion}).catch(console.error);
    }
  }

  // Un toque marca o desmarca (tocar la misma opción de nuevo la saca) — no
  // hace falta un botón "Guardar" aparte, pensado para marcar desde el
  // celular sin fricción.
  function marcarRespuesta(k) {
    const nuevo = respuestaTipo === k ? "" : k;
    setRespuestaTipo(nuevo);
    if (c.id && window.CRM_API) {
      window.CRM_API.put('/contactos/' + c.id, { respuesta_tipo: nuevo || null, respuesta_en: nuevo ? new Date().toISOString() : null })
        .then(() => { if (onUpdate) onUpdate(); }).catch(console.error);
    }
  }
  function saveRespuestaNota() {
    if (c.id && respuestaNota !== (c.respuestaNota || "") && window.CRM_API) {
      window.CRM_API.put('/contactos/' + c.id, { respuesta_nota: respuestaNota.trim() || null }).catch(console.error);
    }
  }

  function registrarHito(tipo, label) {
    if (!c.id || !window.CRM_API) return;
    window.CRM_API.post('/eventos', { tipo, contacto_id: c.id })
      .then((r) => { setHitoMsg('✓ ' + label + ' · +' + (r.xp || 0) + ' XP'); setTimeout(() => setHitoMsg(''), 2200); })
      .catch(() => { setHitoMsg('No se pudo registrar, probá de nuevo'); setTimeout(() => setHitoMsg(''), 2200); });
  }

  function eliminar() {
    if (!c.id || !window.CRM_API) return;
    if (!confirm('¿Eliminar a ' + c.nombre + '? Esta acción no se puede deshacer.')) return;
    window.CRM_API.delete('/contactos/' + c.id).then(() => { onClose(); if(onUpdate) onUpdate(); }).catch(e => alert('Error: ' + e.message));
  }

  const stageOrder = ["caliente", "media", "fria", "sin"];

  return (
    <React.Fragment>
      <div className="drawer-backdrop" onClick={onClose}></div>
      <aside className="drawer" role="dialog" aria-label={"Detalle de " + c.nombre}>
        <button className="drawer-close" onClick={onClose} aria-label="Cerrar"><Icon.x /></button>
        <div className="drawer-scroll">
          <div className="dh">
            <Avatar iniciales={c.iniciales} />
            <div style={{ minWidth: 0 }}>
              <h2 className="dh-name">{c.nombre}</h2>
              <div className="dh-sub">
                <StageTag etapa={etapa} />
                {dias != null && <span className={"dh-time" + (urgente ? " warn" : "")}>{tiempoSinHablar(dias)}</span>}
              </div>
            </div>
          </div>

          {cumpleHoy && (
            <div className="bday-note"><Icon.gift /> <b>Hoy es su cumpleaños.</b> Aprovechá para saludar.</div>
          )}

          <button className="btn-wa-full" onClick={() => onWhatsapp({ ...c, mensaje })}>
            <Icon.wa /> {cumpleHoy ? "Saludar por WhatsApp" : "Escribir por WhatsApp"}
          </button>

          <div className="dsection">
            <div className="dlabel"><Icon.target /> Qué querés lograr <span className="auto">· se guarda solo</span></div>
            <textarea
              className="daction-input"
              value={accion}
              placeholder="Anotá la próxima acción con esta persona…"
              onChange={(e) => setAccion(e.target.value)}
              onBlur={saveAccion}
            />
          </div>

          {mensaje && (
            <div className="dsection">
              <div className="dlabel"><Icon.wa /> {cumpleHoy ? "Saludo de cumpleaños" : "Mensaje sugerido"}</div>
              <div className="dmsg">{mensaje}</div>
              <div className="dmsg-actions">
                <button className={"dmsg-btn" + (copied ? " copied" : "")} onClick={copiar}>
                  {copied ? <React.Fragment><Icon.check /> Copiado</React.Fragment> : <React.Fragment><Icon.copy /> Copiar</React.Fragment>}
                </button>
                <button className="dmsg-btn" onClick={() => onWhatsapp({ ...c, mensaje })}><Icon.arrow /> Abrir chat</button>
              </div>
            </div>
          )}

          <div className="dsection">
            <div className="dlabel">Datos</div>
            <div className="dfacts">
              {necesidad && <div className="dfact"><span className="k">Necesita</span><span className="v">{necesidad}</span></div>}
              {c.cumple && <div className="dfact"><span className="k">Cumpleaños</span><span className="v">{formatoCumple(c.cumple)}{cumpleHoy ? " · hoy" : ""}</span></div>}
              {c.telefono && <div className="dfact"><span className="k">Teléfono</span><span className="v"><a href={"tel:+54" + c.telefono}>+54 {c.telefono}</a></span></div>}
              {c.contexto && c.contexto.length > 0 && (
                <div className="dfact"><span className="k">Contexto</span><span className="v"><span className="dchips">{c.contexto.map((x, i) => <span className="chip" key={i}>{x}</span>)}</span></span></div>
              )}
            </div>
          </div>

          <div className="dsection">
            <div className="dlabel">Hitos con este contacto <span className="auto">· suma XP en Team Quest</span></div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <button className="dmsg-btn" onClick={() => registrarHito('llamada', 'Llamada registrada')}>📞 Registré una llamada</button>
              <button className="dmsg-btn" onClick={() => registrarHito('visita', 'Visita registrada')}>🚪 Hice una visita a la propiedad</button>
              <button className="dmsg-btn" onClick={() => registrarHito('reunion', 'Reunión registrada')}>📅 Registré una reunión</button>
              <button className="dmsg-btn" onClick={() => registrarHito('captacion', 'Captación registrada')}>🏠 Cerré una captación/operación</button>
            </div>
            {hitoMsg && <div style={{ fontSize: 'calc(12.5px * var(--fs-scale))', color: 'var(--primary, #E0633A)', marginTop: 6, fontWeight: 600 }}>{hitoMsg}</div>}
          </div>

          <div className="dsection">
            <div className="dlabel">Respondió <span className="auto">· un toque para marcar</span></div>
            <div className="dstage-picker">
              {RESPUESTA_OPCIONES.map((o) => {
                const active = respuestaTipo === o.k;
                return (
                  <button key={o.k} className={"dstage-opt" + (active ? " active" : "")}
                    style={active ? { borderColor: o.color, background: o.soft, color: o.color } : null}
                    onClick={() => marcarRespuesta(o.k)}>
                    <span className="dot" style={{ background: o.color }}></span>{o.label}
                  </button>
                );
              })}
            </div>
            <input
              className="daction-input"
              style={{ marginTop: 8 }}
              placeholder="Nota corta (opcional)"
              value={respuestaNota}
              onChange={(e) => setRespuestaNota(e.target.value)}
              onBlur={saveRespuestaNota}
            />
          </div>

          <div className="dsection">
            <div className="dlabel">Etapa</div>
            <div className="dstage-picker">
              {stageOrder.map((k) => {
                const s = STAGE[k];
                const active = etapa === k;
                return (
                  <button key={k} className={"dstage-opt" + (active ? " active" : "")}
                    style={active ? { borderColor: s.color, background: s.soft, color: s.color } : null}
                    onClick={() => saveEtapa(k)}>
                    <span className="dot" style={{ background: s.color }}></span>{s.label}
                  </button>
                );
              })}
            </div>
          </div>
        </div>

        <div className="drawer-foot">
          <button className={"btn btn-done" + (hecho ? " is-done" : "")} onClick={() => onToggleDone && onToggleDone(c.id)}>
            <Icon.check /> {hecho ? "Ya hablé hoy" : "Marcar como hablado"}
          </button>
          <button onClick={eliminar} style={{background:'transparent',border:'1px solid #fecaca',color:'#dc2626',borderRadius:'11px',padding:'12px 16px',fontWeight:600,fontFamily:'inherit',cursor:'pointer',fontSize:'calc(14px * var(--fs-scale))'}}>Eliminar</button>
        </div>
      </aside>
    </React.Fragment>
  );
}

Object.assign(window, { HoyLista, HoyEnfoque, InicioAsistente, Cartera, NuevoContacto, LogroRapido, PersonCard, ContactoDetalle, ClasificarRapido });

