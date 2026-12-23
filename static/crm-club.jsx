// CLUB DE REFERIDOS — gestión del lado del agente. Rediseñado según las
// reglas de experiencia de uso: botones de 48px+, una fila con scroll para
// los sub-tabs, "Deshacer" en vez de confirmar, pantallas vacías que
// enseñan. La página pública que ven los contactos vive aparte
// (templates/club_publico.html, sin login).
const { useState: useStateCL, useEffect: useEffectCL } = React;

const CLUB_SUBTABS = [
  ["inscripcion", "Inscriptos"],
  ["respuestas", "Respuestas"],
  ["seguimiento", "Respondió"],
  ["recomendaciones", "Recomendaciones"],
  ["beneficios", "Beneficios"],
  ["canjes", "Canjes"],
  ["envio", "Envío del mes"],
  ["perfil", "Mi perfil"],
];

const CLUB_MUDANZA_LABEL = { si: "Piensa mudarse", tal_vez: "Tal vez se mude", no: "No piensa mudarse" };

const CLUB_ESTADO_LABEL = {
  recibida: "Recibida", contactada: "Contactada", reunion: "Reunión", visita: "Visita",
  tasacion: "Tasación", operacion: "Operación", descartada: "Descartada",
};

/* ── Aviso de "Deshacer" (regla 6: deshacer en vez de confirmar) ──────── */
function UndoToast({ texto, onDeshacer, onFin }) {
  useEffectCL(() => {
    const t = setTimeout(onFin, 5000);
    return () => clearTimeout(t);
  }, []);
  return (
    <div className="club-undo">
      <span>{texto}</span>
      {onDeshacer && <button onClick={() => { onDeshacer(); onFin(); }}>Deshacer</button>}
    </div>
  );
}

/* ── Mensaje de bienvenida (listo para enviar, no se manda solo) ──────── */
function ClubBienvenidaModal({ info, onClose }) {
  const [copiado, setCopiado] = useStateCL(false);
  function copiar() {
    navigator.clipboard && navigator.clipboard.writeText(info.mensaje);
    setCopiado(true);
    setTimeout(() => setCopiado(false), 1600);
  }
  function abrirWhatsapp() {
    const digits = (info.telefono || "").replace(/\D/g, "");
    window.open("https://wa.me/" + (digits ? "549" + digits : "") + "?text=" + encodeURIComponent(info.mensaje), "mt90_club_bienvenida");
  }
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="m-kicker">Club de referidos</div>
        <h2>¡{(info.nombre || "").split(" ")[0] || "Listo"} ya está en el Club!</h2>
        <p className="aj-tip">Ya tiene 100 puntos de bienvenida. Avisale:</p>
        <div className="dsection">
          <div className="dmsg" style={{ whiteSpace: "pre-line" }}>{info.mensaje}</div>
          <div className="dmsg-actions">
            <button className={"dmsg-btn" + (copiado ? " copied" : "")} onClick={copiar}>{copiado ? "Copiado" : "Copiar"}</button>
            <button className="dmsg-btn" onClick={abrirWhatsapp}>Abrir chat</button>
          </div>
        </div>
        <div className="modal-actions">
          <button className="club-btn" onClick={onClose}>Listo</button>
        </div>
      </div>
    </div>
  );
}

/* ── Carga manual de respuesta (le contestó por WhatsApp, sin link) ───── */
function ClubRespuestaManualModal({ contacto, onClose, onGuardada }) {
  const [mudanza, setMudanza] = useStateCL("");
  const [referidoNombre, setReferidoNombre] = useStateCL("");
  const [referidoTelefono, setReferidoTelefono] = useStateCL("");
  const [referidoEmail, setReferidoEmail] = useStateCL("");
  const [guardando, setGuardando] = useStateCL(false);
  const [error, setError] = useStateCL(null);

  async function guardar() {
    if (!mudanza) { setError("Elegí una opción"); return; }
    setGuardando(true);
    setError(null);
    try {
      const r = await window.CRM_API.post(`/club/contactos/${contacto.id}/respuesta_manual`, {
        mudanza, referido_nombre: referidoNombre.trim() || null,
        referido_telefono: referidoTelefono.trim() || null, referido_email: referidoEmail.trim() || null,
      });
      onGuardada(r);
    } catch (e) { setError(e.message); setGuardando(false); }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="m-kicker">Club de referidos</div>
        <h2>Cargar lo que contestó {(contacto.nombre || "").split(" ")[0] || ""}</h2>
        <p className="aj-tip">Para cuando te respondió por WhatsApp directamente, sin pasar por el link.</p>
        <div className="club-field">
          <label>¿Piensa comprar, vender o alquilar?</label>
          <select className="club-input" value={mudanza} onChange={(e) => setMudanza(e.target.value)}>
            <option value="">Elegir…</option>
            <option value="si">Sí</option>
            <option value="tal_vez">Tal vez</option>
            <option value="no">No</option>
          </select>
        </div>
        <div className="club-field">
          <label>¿Le dio el nombre de alguien? (opcional)</label>
          <input className="club-input" placeholder="Nombre" value={referidoNombre} onChange={(e) => setReferidoNombre(e.target.value)} />
        </div>
        {referidoNombre.trim() && (
          <React.Fragment>
            <div className="club-field">
              <label>Teléfono del referido</label>
              <input className="club-input" placeholder="Teléfono" value={referidoTelefono} onChange={(e) => setReferidoTelefono(e.target.value)} />
            </div>
            <div className="club-field">
              <label>Email del referido (opcional)</label>
              <input className="club-input" placeholder="Email" value={referidoEmail} onChange={(e) => setReferidoEmail(e.target.value)} />
            </div>
          </React.Fragment>
        )}
        {error && <p className="club-error">{error}</p>}
        <div className="modal-actions">
          <button className="club-btn-secundario" onClick={onClose} disabled={guardando}>Cancelar</button>
          <button className="club-btn" onClick={guardar} disabled={guardando}>{guardando ? "Guardando…" : "Guardar respuesta"}</button>
        </div>
      </div>
    </div>
  );
}

/* ── Inscripción al club ──────────────────────────────────────────────── */
function ClubInscripcion() {
  const [contactos, setContactos] = useStateCL(null);
  const [q, setQ] = useStateCL("");
  const [seleccion, setSeleccion] = useStateCL({});
  const [cargando, setCargando] = useStateCL(null);
  const [copiadoId, setCopiadoId] = useStateCL(null);
  const [undo, setUndo] = useStateCL(null);
  const [bienvenida, setBienvenida] = useStateCL(null);
  const [nombreClub, setNombreClub] = useStateCL("Club de referidos");
  const [filtroPuntos, setFiltroPuntos] = useStateCL("todos");
  const [respuestaManual, setRespuestaManual] = useStateCL(null);

  function cargar() {
    window.CRM_API.get("/club/contactos").then((r) => setContactos(r.contactos || [])).catch(() => setContactos([]));
  }
  useEffectCL(() => {
    cargar();
    window.CRM_API.get("/club/perfil").then((r) => setNombreClub(r.nombre_club || "Club de referidos")).catch(() => {});
  }, []);

  const filtrados = (contactos || [])
    .filter((c) => !q.trim() || (c.nombre || "").toLowerCase().includes(q.toLowerCase()))
    .filter((c) => filtroPuntos !== "250" || (c.club_activo && (c.saldo || 0) >= 250));
  const activos = (contactos || []).filter((c) => c.club_activo);
  const con250 = activos.filter((c) => (c.saldo || 0) >= 250).length;
  const seleccionados = Object.keys(seleccion).filter((k) => seleccion[k]).map(Number);

  async function activar(cid, silencioso) {
    setCargando(cid);
    try {
      const r = await window.CRM_API.post(`/club/contactos/${cid}/activar`, {});
      cargar();
      if (silencioso) {
        setCargando(null);
        return;
      }
      if (r.bienvenida_otorgada) {
        const c = (contactos || []).find((x) => x.id === cid) || {};
        const primer = (c.nombre || "").split(" ")[0] || "¡Hola!";
        const link = window.location.origin + "/club/" + r.club_token;
        const agenteNombre = window._AGENTE_NOMBRE || "";
        const mensaje = `¡Hola, ${primer}! Soy ${agenteNombre}.\nArmé el ${nombreClub} para agradecer a la gente que me acompaña, y ya tenés 100 puntos de regalo.\n\nCómo funciona: sumás puntos y los cambiás por regalos.\n\nPara empezar, respondé la encuesta de 1 minuto que está en tu página y sumás 150 puntos más 👇\n${link}`;
        setBienvenida({ nombre: c.nombre, telefono: c.telefono, mensaje });
      } else {
        setUndo({ texto: "Contacto inscripto", onDeshacer: () => desactivar(cid, true) });
      }
    } catch (e) { alert(e.message); }
    setCargando(null);
  }
  async function desactivar(cid, silencioso) {
    setCargando(cid);
    try {
      await window.CRM_API.post(`/club/contactos/${cid}/desactivar`, {});
      cargar();
      if (!silencioso) setUndo({ texto: "Contacto sacado del club", onDeshacer: () => activar(cid, true) });
    } catch (e) { alert(e.message); }
    setCargando(null);
  }
  async function activarSeleccionados() {
    if (seleccionados.length === 0) return;
    setCargando("lote");
    try {
      await window.CRM_API.post("/club/contactos/activar_lote", { ids: seleccionados });
      setSeleccion({});
      cargar();
    } catch (e) { alert(e.message); }
    setCargando(null);
  }
  function copiarLink(c) {
    const url = window.location.origin + "/club/" + c.club_token;
    navigator.clipboard && navigator.clipboard.writeText(url);
    setCopiadoId(c.id);
    setTimeout(() => setCopiadoId(null), 1600);
  }

  if (contactos !== null && contactos.length === 0) {
    return <div className="club-vacio"><p>Todavía no tenés contactos cargados en el CRM. Cargalos primero y después volvé para sumarlos al Club.</p></div>;
  }

  return (
    <div className="fade-in">
      <div style={{ display: "flex", gap: 10, marginBottom: 14, flexWrap: "wrap", alignItems: "center" }}>
        <input className="club-input" placeholder="Buscar por nombre…" value={q} onChange={(e) => setQ(e.target.value)} style={{ flex: "1 1 240px" }} />
        <select className="club-input" value={filtroPuntos} onChange={(e) => setFiltroPuntos(e.target.value)} style={{ flex: "0 0 auto" }}>
          <option value="todos">Todos los inscriptos</option>
          <option value="250">Ya llegaron a 250 pts ({con250})</option>
        </select>
        {seleccionados.length > 0 && (
          <button className="club-btn" disabled={cargando === "lote"} onClick={activarSeleccionados}>
            {cargando === "lote" ? "Inscribiendo…" : `Inscribir ${seleccionados.length}`}
          </button>
        )}
      </div>
      {contactos === null && <p className="tq-muted">Cargando…</p>}
      {filtrados.map((c) => (
        <div className="club-row" key={c.id}>
          {!c.club_activo && (
            <input type="checkbox" checked={!!seleccion[c.id]} onChange={(e) => setSeleccion((s) => ({ ...s, [c.id]: e.target.checked }))} style={{ width: 22, height: 22, flexShrink: 0 }} />
          )}
          <div className="club-row-main">
            <div className="club-row-title">
              {c.nombre || "Sin nombre"}
              {c.club_activo && (c.saldo || 0) >= 250 && <span className="club-badge-250">250+</span>}
            </div>
            <div className="club-row-sub">{c.club_activo ? `${c.saldo} puntos` : (c.telefono || "sin teléfono")}</div>
          </div>
          <div className="club-row-actions">
            <button className="club-btn-secundario" onClick={() => setRespuestaManual(c)}>Cargar respuesta</button>
            {c.club_activo ? (
              <React.Fragment>
                <button className="club-btn-secundario" onClick={() => copiarLink(c)}>{copiadoId === c.id ? "¡Copiado!" : "Copiar link"}</button>
                <button className="club-btn-secundario club-btn-peligro" disabled={cargando === c.id} onClick={() => desactivar(c.id)}>Sacar del club</button>
              </React.Fragment>
            ) : (
              <button className="club-btn" disabled={cargando === c.id} onClick={() => activar(c.id)}>{cargando === c.id ? "…" : "Inscribir"}</button>
            )}
          </div>
        </div>
      ))}
      {undo && <UndoToast texto={undo.texto} onDeshacer={undo.onDeshacer} onFin={() => setUndo(null)} />}
      {bienvenida && <ClubBienvenidaModal info={bienvenida} onClose={() => setBienvenida(null)} />}
      {respuestaManual && (
        <ClubRespuestaManualModal
          contacto={respuestaManual}
          onClose={() => setRespuestaManual(null)}
          onGuardada={(r) => {
            setRespuestaManual(null);
            cargar();
            setUndo({ texto: `Respuesta cargada · +${r.puntos_otorgados} puntos${r.quiere_operar ? " · marcado como Caliente para llamar" : ""}` });
          }}
        />
      )}
    </div>
  );
}

/* ── Recomendaciones ──────────────────────────────────────────────────── */
function ClubNuevaRecomendacion({ onClose, onCreada }) {
  const [recomienda, setRecomienda] = useStateCL(null);
  const [recomendado, setRecomendado] = useStateCL(null);
  const [guardando, setGuardando] = useStateCL(false);
  const [error, setError] = useStateCL(null);

  async function guardar() {
    if (!recomienda || !recomendado) return;
    setGuardando(true);
    setError(null);
    try {
      await window.CRM_API.post("/club/recomendaciones", { contacto_que_recomienda_id: recomienda.id, contacto_recomendado_id: recomendado.id });
      onCreada();
    } catch (e) { setError(e.message); }
    setGuardando(false);
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="m-kicker">Club de referidos</div>
        <h2>Cargar recomendación</h2>
        <div className="club-field">
          <label>¿Quién recomendó?</label>
          {!recomienda ? <DVBuscarContacto onPick={setRecomienda} /> : (
            <div className="dv-contacto-chip">{recomienda.nombre} <button type="button" onClick={() => setRecomienda(null)}>cambiar</button></div>
          )}
        </div>
        <div className="club-field">
          <label>¿A quién recomendó?</label>
          {!recomendado ? <DVBuscarContacto onPick={setRecomendado} /> : (
            <div className="dv-contacto-chip">{recomendado.nombre} <button type="button" onClick={() => setRecomendado(null)}>cambiar</button></div>
          )}
        </div>
        {error && <p className="tq-error">{error}</p>}
        <div className="modal-actions">
          <button className="club-btn" disabled={guardando || !recomienda || !recomendado} onClick={guardar}>{guardando ? "Guardando…" : "Guardar"}</button>
          <button className="club-btn-secundario" onClick={onClose}>Cancelar</button>
        </div>
      </div>
    </div>
  );
}

function ClubRecomendaciones() {
  const [recos, setRecos] = useStateCL(null);
  const [modalNueva, setModalNueva] = useStateCL(false);
  const [ocupado, setOcupado] = useStateCL(null);

  function cargar() {
    window.CRM_API.get("/club/recomendaciones").then((r) => setRecos(r.recomendaciones || [])).catch(() => setRecos([]));
  }
  useEffectCL(cargar, []);

  async function cambiarEstado(id, estado) {
    setOcupado(id);
    try { await window.CRM_API.put(`/club/recomendaciones/${id}`, { estado }); cargar(); } catch (e) { alert(e.message); }
    setOcupado(null);
  }
  async function validar(id) {
    setOcupado(id);
    try { await window.CRM_API.post(`/club/recomendaciones/${id}/validar`, {}); cargar(); } catch (e) { alert(e.message); }
    setOcupado(null);
  }

  if (recos !== null && recos.length === 0 && !modalNueva) {
    return (
      <div className="club-vacio">
        <p>Todavía no cargaste ninguna recomendación. Son los referidos que te traen tus contactos del Club.</p>
        <button className="club-btn" onClick={() => setModalNueva(true)}>+ Cargar la primera</button>
        {modalNueva && <ClubNuevaRecomendacion onClose={() => setModalNueva(false)} onCreada={() => { setModalNueva(false); cargar(); }} />}
      </div>
    );
  }

  return (
    <div className="fade-in">
      <button className="club-btn" style={{ marginBottom: 14 }} onClick={() => setModalNueva(true)}>+ Cargar recomendación</button>
      {recos === null && <p className="tq-muted">Cargando…</p>}
      {recos && recos.map((r) => (
        <div className="club-row" key={r.id}>
          <div className="club-row-main">
            <div className="club-row-title">{r._recomienda || "—"} → {r._recomendado || "—"}</div>
            <div className="club-row-sub">
              {(r.fecha || "").slice(0, 10)}
              {!r.validada && <span className="club-btn-chip" style={{ marginLeft: 8, minHeight: "auto", padding: "2px 10px", fontSize: 12, cursor: "default" }}>Por validar</span>}
            </div>
          </div>
          <div className="club-row-actions">
            {!r.validada ? (
              <button className="club-btn" disabled={ocupado === r.id} onClick={() => validar(r.id)}>{ocupado === r.id ? "…" : "Validar"}</button>
            ) : (
              <select className="club-estado-select" value={r.estado} disabled={ocupado === r.id} onChange={(e) => cambiarEstado(r.id, e.target.value)}>
                {Object.entries(CLUB_ESTADO_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            )}
          </div>
        </div>
      ))}
      {modalNueva && <ClubNuevaRecomendacion onClose={() => setModalNueva(false)} onCreada={() => { setModalNueva(false); cargar(); }} />}
    </div>
  );
}

/* ── Beneficios ────────────────────────────────────────────────────────── */
function ClubBeneficios() {
  const [beneficios, setBeneficios] = useStateCL(null);
  const [abierto, setAbierto] = useStateCL(false);
  const [nombre, setNombre] = useStateCL("");
  const [descripcion, setDescripcion] = useStateCL("");
  const [costo, setCosto] = useStateCL("");
  const [guardando, setGuardando] = useStateCL(false);
  const [undo, setUndo] = useStateCL(null);
  const [editandoId, setEditandoId] = useStateCL(null);
  const [editCosto, setEditCosto] = useStateCL("");
  const [editStock, setEditStock] = useStateCL("");
  const [guardandoEdit, setGuardandoEdit] = useStateCL(false);

  function cargar() {
    window.CRM_API.get("/club/beneficios").then((r) => setBeneficios(r.beneficios || [])).catch(() => setBeneficios([]));
  }
  useEffectCL(cargar, []);

  async function crear() {
    if (!nombre.trim() || !costo) return;
    setGuardando(true);
    try {
      await window.CRM_API.post("/club/beneficios", { nombre: nombre.trim(), descripcion: descripcion.trim() || null, costo_puntos: parseInt(costo, 10) });
      setNombre(""); setDescripcion(""); setCosto(""); setAbierto(false);
      cargar();
    } catch (e) { alert(e.message); }
    setGuardando(false);
  }
  async function setActivo(b, activo, silencioso) {
    try {
      await window.CRM_API.put(`/club/beneficios/${b.id}`, { activo });
      cargar();
      if (!silencioso) setUndo({ texto: activo ? "Beneficio activado" : "Beneficio desactivado", onDeshacer: () => setActivo(b, !activo, true) });
    } catch (e) {}
  }
  function abrirEdicion(b) {
    setEditandoId(b.id);
    setEditCosto(String(b.costo_puntos));
    setEditStock(b.stock == null ? "" : String(b.stock));
  }
  async function guardarEdicion(id) {
    if (!editCosto) return;
    setGuardandoEdit(true);
    try {
      await window.CRM_API.put(`/club/beneficios/${id}`, { costo_puntos: parseInt(editCosto, 10), stock: editStock ? parseInt(editStock, 10) : null });
      setEditandoId(null);
      cargar();
    } catch (e) { alert(e.message); }
    setGuardandoEdit(false);
  }
  async function recrear(b) {
    try {
      await window.CRM_API.post("/club/beneficios", { nombre: b.nombre, descripcion: b.descripcion, costo_puntos: b.costo_puntos, stock: b.stock });
      cargar();
    } catch (e) {}
  }
  async function eliminar(b) {
    try {
      await window.CRM_API.delete(`/club/beneficios/${b.id}`);
      setEditandoId(null);
      cargar();
      setUndo({ texto: "Beneficio eliminado", onDeshacer: () => recrear(b) });
    } catch (e) { alert(e.message); }
  }

  if (beneficios !== null && beneficios.length === 0 && !abierto) {
    return (
      <div className="club-vacio">
        <p>Todavía no cargaste beneficios. Son los regalos que tus contactos canjean con sus puntos.</p>
        <button className="club-btn" onClick={() => setAbierto(true)}>+ Cargar el primero</button>
      </div>
    );
  }

  return (
    <div className="fade-in">
      <button className="club-btn" style={{ marginBottom: 14 }} onClick={() => setAbierto((v) => !v)}>{abierto ? "✕ Cancelar" : "+ Nuevo beneficio"}</button>
      {abierto && (
        <div className="club-row" style={{ flexDirection: "column", alignItems: "stretch", gap: 12 }}>
          <input className="club-input" value={nombre} onChange={(e) => setNombre(e.target.value)} placeholder="Nombre del beneficio" />
          <input className="club-input" value={descripcion} onChange={(e) => setDescripcion(e.target.value)} placeholder="Descripción (opcional)" />
          <input className="club-input" type="number" value={costo} onChange={(e) => setCosto(e.target.value)} placeholder="Costo en puntos" />
          <button className="club-btn" disabled={guardando || !nombre.trim() || !costo} onClick={crear}>{guardando ? "Guardando…" : "Guardar beneficio"}</button>
        </div>
      )}
      {beneficios === null && <p className="tq-muted">Cargando…</p>}
      {beneficios && beneficios.map((b) => (
        editandoId === b.id ? (
          <div className="club-row" style={{ flexDirection: "column", alignItems: "stretch", gap: 10 }} key={b.id}>
            <div className="club-row-title">{b.nombre}</div>
            <input className="club-input" type="number" value={editCosto} onChange={(e) => setEditCosto(e.target.value)} placeholder="Costo en puntos" />
            <input className="club-input" type="number" value={editStock} onChange={(e) => setEditStock(e.target.value)} placeholder="Stock (vacío = sin límite)" />
            <div style={{ display: "flex", gap: 8 }}>
              <button className="club-btn" disabled={guardandoEdit || !editCosto} onClick={() => guardarEdicion(b.id)}>{guardandoEdit ? "Guardando…" : "Guardar"}</button>
              <button className="club-btn-secundario" onClick={() => setEditandoId(null)}>Cancelar</button>
              <button className="club-btn-peligro" onClick={() => eliminar(b)}>Eliminar</button>
            </div>
          </div>
        ) : (
          <div className="club-row" key={b.id}>
            <div className="club-row-main">
              <div className="club-row-title">{b.nombre}</div>
              <div className="club-row-sub">
                {b.costo_puntos} puntos{b.descripcion ? " · " + b.descripcion : ""}{b.stock != null ? ` · stock: ${b.stock}` : ""}
              </div>
            </div>
            <div className="club-row-actions">
              <button className="club-btn-secundario" onClick={() => abrirEdicion(b)}>Editar</button>
              <button className={"club-btn-chip" + (b.activo ? " on" : "")} onClick={() => setActivo(b, !b.activo)}>{b.activo ? "Activo" : "Inactivo"}</button>
            </div>
          </div>
        )
      ))}
      {undo && <UndoToast texto={undo.texto} onDeshacer={undo.onDeshacer} onFin={() => setUndo(null)} />}
    </div>
  );
}

/* ── Canjes (vista, Fase 1) ────────────────────────────────────────────── */
function ClubCanjes() {
  const [canjes, setCanjes] = useStateCL(null);
  useEffectCL(() => {
    window.CRM_API.get("/club/canjes").then((r) => setCanjes(r.canjes || [])).catch(() => setCanjes([]));
  }, []);

  if (canjes !== null && canjes.length === 0) {
    return <div className="club-vacio"><p>Todavía no te pidieron ningún canje. Van a aparecer acá apenas alguien use sus puntos.</p></div>;
  }

  return (
    <div className="fade-in">
      {canjes === null && <p className="tq-muted">Cargando…</p>}
      {canjes && canjes.map((c) => (
        <div className="club-row" key={c.id}>
          <div className="club-row-main">
            <div className="club-row-title">{(c._contacto && c._contacto.nombre) || "—"} · {(c._beneficio && c._beneficio.nombre) || "—"}</div>
            <div className="club-row-sub">{(c.fecha_pedido || "").slice(0, 10)} · {(c._beneficio && c._beneficio.costo_puntos) || "?"} puntos</div>
          </div>
          <div className="club-row-actions">
            <span className={"dif-chip dif-chip-" + (c.estado === "entregado" ? "buena" : c.estado === "cancelado" ? "baja" : "media")}>{c.estado}</span>
          </div>
        </div>
      ))}
    </div>
  );
}

/* ── Respuestas de la encuesta mensual ─────────────────────────────────── */
function ClubRespuestas() {
  const [respuestas, setRespuestas] = useStateCL(null);

  useEffectCL(() => {
    window.CRM_API.get("/club/respuestas").then((r) => setRespuestas(r.respuestas || [])).catch(() => setRespuestas([]));
  }, []);

  function abrirWhatsapp(r) {
    const digits = (r.telefono || "").replace(/\D/g, "");
    if (!digits) return;
    window.open("https://wa.me/549" + digits, "mt90_club_whatsapp");
  }

  if (respuestas !== null && respuestas.length === 0) {
    return <div className="club-vacio"><p>Todavía nadie respondió la encuesta mensual.</p></div>;
  }

  return (
    <div className="fade-in">
      {respuestas === null && <p className="tq-muted">Cargando…</p>}
      {respuestas && (
        <p className="tq-muted" style={{ marginBottom: 14 }}>
          El objetivo de la encuesta es el referido, no la respuesta en sí — arriba están los que dieron una señal
          (piensan mudarse o conocen a alguien) pero todavía no dejaron el dato de esa persona. Esos conviene llamarlos.
        </p>
      )}
      {respuestas && respuestas.map((r) => {
        const senal = r.mudanza === "si" || r.conoce === "si" ? "fuerte" : r.mudanza === "tal_vez" ? "media" : null;
        const sinReferido = senal && !r.recomienda_a;
        const quiereOperar = r.mudanza === "si" || r.mudanza === "tal_vez";
        return (
          <div className="club-row" key={r.contacto_id + "-" + r.periodo}>
            <div className="club-row-main">
              <div className="club-row-title">
                {r.nombre}
                {quiereOperar && <span className="club-badge-250" style={{ background: "#dc2626" }}>quiere operar — llamar</span>}
                {sinReferido && <span className="club-badge-250" style={{ background: senal === "fuerte" ? "#dc2626" : "#d97706" }}>sin referido</span>}
              </div>
              <div className="club-row-sub">
                {CLUB_MUDANZA_LABEL[r.mudanza] || "—"} · {r.conoce === "si" ? "conoce a alguien" : "no conoce a nadie"}
                {r.atencion ? ` · atención ${r.atencion}/5` : ""}
                {r.recomienda_a ? ` · recomendó a ${r.recomienda_a}` : ""} · {r.periodo}
              </div>
            </div>
            <div className="club-row-actions">
              <button className="club-btn-secundario" onClick={() => abrirWhatsapp(r)}>WhatsApp</button>
            </div>
          </div>
        );
      })}
    </div>
  );
}

/* ── Envío del mes ─────────────────────────────────────────────────────── */
function ClubEnvio() {
  const [datos, setDatos] = useStateCL(null);
  const [marcando, setMarcando] = useStateCL(null);

  function cargar() {
    window.CRM_API.get("/club/envio_mes").then(setDatos).catch(() => setDatos({ contactos: [] }));
  }
  useEffectCL(cargar, []);

  function abrirWhatsapp(c, mensaje) {
    const digits = (c.telefono || "").replace(/\D/g, "");
    window.open("https://wa.me/" + (digits ? "549" + digits : "") + "?text=" + encodeURIComponent(mensaje || c.mensaje), "mt90_club_whatsapp");
  }
  async function marcar(c) {
    setMarcando(c.id);
    try { await window.CRM_API.post(`/club/envio_mes/${c.id}/marcar`, {}); cargar(); } catch (e) {}
    setMarcando(null);
  }

  if (!datos) return <p className="tq-muted">Cargando…</p>;
  const contactos = datos.contactos || [];
  if (contactos.length === 0) {
    return <div className="club-vacio"><p>Todavía no tenés contactos inscriptos en el Club — andá a "Inscriptos" primero.</p></div>;
  }

  return (
    <div className="fade-in">
      <p className="tq-muted" style={{ marginBottom: 14 }}>
        {datos.periodo} · {contactos.filter((c) => c.enviado).length} de {contactos.length} ya enviados
        {datos.tieneVideo && ` · ${datos.vistosVideo} vieron el video`}
      </p>
      {contactos.map((c) => (
        <div className="club-row" key={c.id}>
          <div className="club-row-main">
            <div className="club-row-title">{c.nombre}</div>
            <div className="club-row-sub">{c.respondio ? "Respondió la encuesta" : "Todavía no respondió"}</div>
          </div>
          <div className="club-row-actions">
            {c.enviado ? (
              <span className="dif-chip dif-chip-buena">Enviado</span>
            ) : (
              <React.Fragment>
                <button className="club-btn-secundario" onClick={() => abrirWhatsapp(c)}>Abrir WhatsApp</button>
                <button className="club-btn" disabled={marcando === c.id} onClick={() => marcar(c)}>{marcando === c.id ? "…" : "Marcar enviado"}</button>
              </React.Fragment>
            )}
            {datos.tieneVideo && c.mensajeVideo && (
              <button className="club-btn-secundario" onClick={() => abrirWhatsapp(c, c.mensajeVideo)}>Enviar video</button>
            )}
          </div>
        </div>
      ))}
    </div>
  );
}

/* ── Mi perfil (color + teléfono para la página pública) ─────────────── */
const CLUB_MENSAJE_ENVIO_DEFECTO =
  "¡Hola, {nombre}! este diciembre el {club} entrega regalos antes de las Fiestas 🎄 Ya tenés {puntos} puntos, y los podés cambiar por premios. Cupos limitados, hasta el 22/12. Entrá acá 👉 {link}";
const CLUB_MENSAJE_VIDEO_DEFECTO = "Hola {nombre}! Mirá esto, te juro que está genial 😄\n\n{link}";

function ClubPerfil() {
  const [color, setColor] = useStateCL("#E0633A");
  const [telefono, setTelefono] = useStateCL("");
  const [nombreClub, setNombreClub] = useStateCL("");
  const [mensajeEnvio, setMensajeEnvio] = useStateCL("");
  const [mensajeVideo, setMensajeVideo] = useStateCL("");
  const [tieneVideo, setTieneVideo] = useStateCL(false);
  const [videoPoster, setVideoPoster] = useStateCL("");
  const [guardando, setGuardando] = useStateCL(false);
  const [msg, setMsg] = useStateCL("");

  useEffectCL(() => {
    window.CRM_API.get("/club/perfil").then((r) => {
      setColor(r.color || "#E0633A"); setTelefono(r.telefono || ""); setNombreClub(r.nombre_club || "");
      setMensajeEnvio(r.mensaje_envio || CLUB_MENSAJE_ENVIO_DEFECTO);
      setMensajeVideo(r.mensaje_video || CLUB_MENSAJE_VIDEO_DEFECTO);
      setTieneVideo(!!r.tiene_video); setVideoPoster(r.video_poster || "");
    }).catch(() => {});
  }, []);

  async function guardar() {
    setGuardando(true);
    setMsg("");
    try {
      await window.CRM_API.put("/club/perfil", {
        color, telefono: telefono.trim(), nombre_club: nombreClub.trim(),
        mensaje_envio: mensajeEnvio.trim(), mensaje_video: mensajeVideo.trim(),
      });
      setMsg("Guardado.");
    } catch (e) { setMsg("Error: " + e.message); }
    setGuardando(false);
  }

  return (
    <div className="fade-in" style={{ maxWidth: 360 }}>
      <div className="club-field">
        <label>Nombre de tu Club <span className="opt">· opcional, ej. "Club Diciembre Team Lugo"</span></label>
        <input className="club-input" value={nombreClub} onChange={(e) => setNombreClub(e.target.value)} placeholder="Club de referidos" />
      </div>
      <div className="club-field">
        <label>Color de tu página pública</label>
        <input type="color" value={color} onChange={(e) => setColor(e.target.value)} style={{ width: 80, height: 48, padding: 2, borderRadius: 10, border: "1.5px solid var(--line-strong)" }} />
      </div>
      <div className="club-field">
        <label>Tu WhatsApp <span className="opt">· para el botón de respaldo en la encuesta</span></label>
        <input className="club-input" value={telefono} onChange={(e) => setTelefono(e.target.value)} placeholder="11 5555 5555" />
      </div>
      <div className="club-field">
        <label>Mensaje de "Envío del mes" <span className="opt">· usá {"{nombre}"}, {"{puntos}"}, {"{club}"} y {"{link}"}, se completan solos</span></label>
        <textarea className="club-input" rows={5} value={mensajeEnvio} onChange={(e) => setMensajeEnvio(e.target.value)} placeholder={CLUB_MENSAJE_ENVIO_DEFECTO} />
      </div>
      <div className="club-field">
        <label>Video del Club <span className="opt">· se carga por soporte, no se sube desde aquí</span></label>
        {tieneVideo ? (
          <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
            {videoPoster && <img src={videoPoster} alt="" style={{ width: 54, height: 54, borderRadius: 10, objectFit: "cover" }} />}
            <span className="dif-chip dif-chip-buena">Video cargado</span>
          </div>
        ) : (
          <span className="tq-muted">Todavía no tenés un video cargado.</span>
        )}
      </div>
      {tieneVideo && (
        <div className="club-field">
          <label>Mensaje para enviar el video <span className="opt">· usá {"{nombre}"} y {"{link}"}, se completan solos</span></label>
          <textarea className="club-input" rows={3} value={mensajeVideo} onChange={(e) => setMensajeVideo(e.target.value)} placeholder={CLUB_MENSAJE_VIDEO_DEFECTO} />
        </div>
      )}
      <button className="club-btn" disabled={guardando} onClick={guardar}>{guardando ? "Guardando…" : "Guardar"}</button>
      {msg && <p className="tq-muted" style={{ marginTop: 8 }}>{msg}</p>}
    </div>
  );
}

/* ── Respondió — seguimiento del "¿cómo respondió?" marcado en la ficha ── */
const SEGUIMIENTO_FILTROS = [
  { k: "interes",      label: "Con interés",  color: "var(--caliente)" },
  { k: "saludo",        label: "Saludo",        color: "var(--media)" },
  { k: "no_respondio",  label: "No respondió",  color: "var(--muted)" },
  { k: "sin_marcar",    label: "Sin marcar",    color: "var(--sin)" },
];

function ClubSeguimiento({ data }) {
  const [filtro, setFiltro] = useStateCL("interes");
  const [q, setQ] = useStateCL("");
  const cartera = (data && data.carteraQueue) || [];

  const porTipo = (k) => k === "sin_marcar" ? cartera.filter(c => !c.respuestaTipo) : cartera.filter(c => c.respuestaTipo === k);
  const filtrados = porTipo(filtro).filter((c) => !q.trim() || (c.nombre || "").toLowerCase().includes(q.toLowerCase()));

  return (
    <div className="fade-in">
      <p className="tq-muted" style={{ marginBottom: 14 }}>
        Marcás "Respondió" desde la ficha de cada contacto. Acá ves cuántos hay de cada tipo — la lista de
        "Con interés" es la que conviene usar para armar los llamados de la semana.
      </p>
      <div className="camp-resumen" style={{ marginBottom: 16 }}>
        {SEGUIMIENTO_FILTROS.map((f) => (
          <button key={f.k} type="button" className={"camp-resumen-tile" + (filtro === f.k ? " camp-resumen-tile-activo" : "")}
            style={{ '--c': f.color, '--cs': f.color + '22' }} onClick={() => setFiltro(f.k)}>
            <span className="camp-resumen-n">{porTipo(f.k).length}</span>
            <span className="camp-resumen-lbl">{f.label}</span>
          </button>
        ))}
      </div>
      <input className="club-input" placeholder="Buscar por nombre…" value={q} onChange={(e) => setQ(e.target.value)} style={{ marginBottom: 14, maxWidth: 320 }} />
      {filtrados.length === 0 ? (
        <div className="club-vacio"><p>No hay nadie en "{SEGUIMIENTO_FILTROS.find(f => f.k === filtro).label}" todavía.</p></div>
      ) : (
        filtrados.map((c) => (
          <div className="club-row" key={c.id}>
            <div className="club-row-main">
              <div className="club-row-title">{c.nombre}</div>
              <div className="club-row-sub">{c.telefono ? ("+54 " + c.telefono) : "sin teléfono"}{c.respuestaNota ? (" · " + c.respuestaNota) : ""}</div>
            </div>
            <div className="club-row-actions">
              {c.telefono && <a className="club-btn-secundario" href={"tel:+54" + c.telefono} style={{ display: "inline-flex", alignItems: "center", justifyContent: "center", textDecoration: "none" }}>Llamar</a>}
            </div>
          </div>
        ))
      )}
    </div>
  );
}

/* ── Orquestación ──────────────────────────────────────────────────────── */
function Club({ data }) {
  const [sub, setSub] = useStateCL("inscripcion");
  return (
    <div className="dv-wrap fade-in">
      <div className="dif-head">
        <h1>Club de referidos</h1>
        <p className="tq-muted">Tus contactos te recomiendan y responden una encuesta mensual, a cambio de puntos.</p>
      </div>
      <div className="club-subtabs">
        {CLUB_SUBTABS.map(([k, label]) => (
          <button key={k} className={"club-subtab" + (sub === k ? " active" : "")} onClick={() => setSub(k)}>{label}</button>
        ))}
      </div>
      {sub === "inscripcion" && <ClubInscripcion />}
      {sub === "respuestas" && <ClubRespuestas />}
      {sub === "seguimiento" && <ClubSeguimiento data={data} />}
      {sub === "recomendaciones" && <ClubRecomendaciones />}
      {sub === "beneficios" && <ClubBeneficios />}
      {sub === "canjes" && <ClubCanjes />}
      {sub === "envio" && <ClubEnvio />}
      {sub === "perfil" && <ClubPerfil />}
    </div>
  );
}

Object.assign(window, { Club });
