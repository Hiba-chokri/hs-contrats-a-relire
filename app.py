"""Contrats à relire en priorité — H&S AI Talent Challenge, challenge 06.

The legal team's tool: the incoming contracts are ranked by the risk that they
will need changes after review, each with its reasons; the lawyer reviews in
that order and records the finding. No automatic legal opinion.

Pages: File de revue · Contrats analysés · Assistant juridique · Fiabilité ·
Journal (audit roles only).

Run:  streamlit run app.py        (offline, no API key, no paid service)
"""

from __future__ import annotations

import time

import pandas as pd
import streamlit as st

from src import auth, contracts, followup, legal_bot, prioritizer, store

st.set_page_config(page_title="Contrats à relire — Juridique", page_icon="⚖️",
                   layout="wide", initial_sidebar_state="expanded")

NAVY, BLUE, RED, ORANGE, GREY, GREEN = ("#0f2a4d", "#2f6fdf", "#d64545", "#e8912d",
                                        "#8a94a6", "#2e9e6b")
st.markdown(f"""
<style>
.block-container {{padding-top: 2rem; max-width: 1250px;}}
h1, h2, h3 {{color: {NAVY};}}
.hero {{background: linear-gradient(120deg, {NAVY} 0%, #1d4f8f 100%); color: white;
        border-radius: 16px; padding: 22px 26px; margin-bottom: 18px;}}
.hero h1 {{color: white; margin: 0; font-size: 1.7rem;}}
.hero p {{color: #d6e2f5; margin: 6px 0 0 0;}}
.tiles {{display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
         gap: 12px; margin: 6px 0 18px 0;}}
.tile {{background: white; border: 1px solid #e3e8f0; border-radius: 14px;
        padding: 14px 16px; box-shadow: 0 1px 2px rgba(15,42,77,.05);}}
.tile .k {{font-size: .78rem; color: #5b6678; text-transform: uppercase;
           letter-spacing: .03em;}}
.tile .v {{font-size: 1.65rem; font-weight: 700; color: {NAVY}; margin-top: 2px;}}
.tile .s {{font-size: .8rem; color: #5b6678;}}
.card {{background: white; border: 1px solid #e3e8f0; border-radius: 14px; color: #1f2a3a;
        padding: 18px 20px; box-shadow: 0 1px 3px rgba(15,42,77,.06); margin-bottom: 10px;}}
.badge {{display: inline-block; padding: 3px 10px; border-radius: 999px;
         font-size: .8rem; font-weight: 600; color: white;}}
.chip {{display: inline-block; background: #eef3fb; color: {NAVY}; border-radius: 8px;
        padding: 4px 10px; margin: 4px 6px 0 0; font-size: .85rem;}}
.why {{background: #fff6ec; border-left: 4px solid {ORANGE}; padding: 8px 12px;
       border-radius: 6px; margin-top: 10px; color: #6b4a1f;}}
.bar {{background: #eef1f6; border-radius: 6px; height: 10px; overflow: hidden;
       margin: 4px 0 12px 0;}}
.bar > div {{height: 10px; border-radius: 6px;}}
.muted {{color: #5b6678; font-size: .85rem;}}
section[data-testid="stSidebar"] {{background: #f5f8fc;}}
</style>""", unsafe_allow_html=True)

PRIO_COLOR = {"Haute": RED, "Moyenne": ORANGE, "Basse": GREY}
PRIO_ICON = {"Haute": "🔴 Haute", "Moyenne": "🟠 Moyenne", "Basse": "⚪ Basse"}
ACTION_FR = {
    "extraction": "Lecture du contrat", "awaiting_human_review": "En attente du juriste",
    "review.approve": "Contrat validé", "review.reject": "Contrat refusé en l'état",
    "handoff": "Transmis à une équipe", "queue.review": "Constat de relecture",
    "model.retrain": "Classement recalculé avec les constats",
    "session.user": "Utilisateur sélectionné", "access.denied": "Action refusée (droits)",
    "legal_bot.question": "Question à l'assistant juridique",
    "users.seed": "Comptes de démonstration créés",
}
DEMO_ROLES = ("juridique", "auditor", "admin")
DEMO_DEFAULT = "youssef"


def action_fr(a: str) -> str:
    if a.startswith("clause_check"):
        return f"Revue des clauses (grille {a.split(':')[-1]})"
    return ACTION_FR.get(a, a)


def pct(x: float) -> str:
    return f"{x:.0%}".replace("%", " %")


def mad(x) -> str:
    return "—" if x is None else f"{x:,.0f}".replace(",", " ") + " MAD"


def tiles(items: list[tuple]) -> None:
    html = "".join(f'<div class="tile"><div class="k">{k}</div><div class="v">{v}</div>'
                   f'<div class="s">{s}</div></div>' for k, v, s in items)
    st.markdown(f'<div class="tiles">{html}</div>', unsafe_allow_html=True)


def badge(prio: str) -> str:
    return f'<span class="badge" style="background:{PRIO_COLOR[prio]}">{prio}</span>'


def hbar(share: float, color: str = BLUE) -> str:
    return (f'<div class="bar"><div style="width:{max(share, 0.01) * 100:.0f}%;'
            f'background:{color}"></div></div>')


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------

store.init_db()
auth.seed_demo_users()
FOLDER = prioritizer.CHALLENGES / "c06"


@st.cache_data
def queue_result(decisions: tuple = ()):
    ch = prioritizer.load(FOLDER)
    extra = prioritizer.extra_labels(ch, dict(decisions)) if decisions else None
    return ch.config, len(ch.history), prioritizer.run(ch, extra)


@st.cache_data
def contract_data():
    return {c.contract_id: c for c in contracts.load_contracts()}, contracts.load_checklist()


@st.cache_resource
def legal_corpus():
    return legal_bot.corpus()


# --------------------------------------------------------------------------
# Sidebar: who is using it (no password in the demo) + navigation
# --------------------------------------------------------------------------

people = [u for u in auth.list_users() if u["active"] and u["role"] in DEMO_ROLES]
by_name = {u["username"]: u for u in people}
names = list(by_name)
with st.sidebar:
    st.markdown("### ⚖️ Revue des contrats")
    st.caption("Direction juridique · données fictives")
    who = st.selectbox("Utilisateur (démo)", names,
                       index=names.index(DEMO_DEFAULT) if DEMO_DEFAULT in names else 0,
                       format_func=lambda n: f"{by_name[n]['display_name']} — "
                                             f"{auth.role_label(by_name[n]['role'])}",
                       key="demo_user")
ME = by_name[who]
if st.session_state.get("_logged_as") != who:
    store.log_event(who, "session.user", None, None, {"role": ME["role"]})
    st.session_state["_logged_as"] = who
CAN_REVIEW = auth.can(ME, "review:contract")
SEES_ALL = auth.can(ME, "audit:all")

PAGES = ["📋 File de revue", "📄 Contrats analysés", "💬 Assistant juridique",
         "📊 Fiabilité du classement"] + (["🗂️ Journal"] if SEES_ALL else [])
with st.sidebar:
    page = st.radio("Navigation", PAGES, label_visibility="collapsed", key="page")
    st.divider()
    if not CAN_REVIEW:
        st.info("Lecture seule : seuls les juristes enregistrent des constats.")
    st.caption("Démo sans mot de passe : changez d'utilisateur pour voir ce que chaque "
               "rôle peut faire. En production, l'identité vient de l'authentification "
               "de l'entreprise.")


# --------------------------------------------------------------------------
# Page 1 — the review queue
# --------------------------------------------------------------------------

def page_queue():
    reviewed = {r["sample_id"]: r for r in store.queue_reviews("c06")}
    retrain = st.session_state.get("retrain", False)
    decisions = tuple(sorted((k, bool(r["needs_change"])) for k, r in reviewed.items()))
    cfg, n_hist, res = queue_result(decisions if retrain else ())
    q, idc = res.queue, cfg["id"]
    feat_fr, seg_fr = cfg["features_fr"], cfg["segments_fr"]

    st.markdown('<div class="hero"><h1>Contrats à relire en priorité</h1>'
                f'<p>{len(q)} contrats reçus, classés selon le risque qu\'ils nécessitent '
                'une modification après revue, avec la raison. Vous relisez dans cet '
                'ordre et vous décidez : l\'outil ne donne aucun avis juridique.</p></div>',
                unsafe_allow_html=True)

    to_review = q[q["a_relire"] == 1]
    ft = res.first_third or {}
    high = next((b for b in res.band_stats if b["band"] == "Haute"), None)
    tiles([
        ("À relire", f"{len(to_review)} / {len(q)}", "au-dessus du seuil de relecture"),
        ("Déjà relus", f"{len(reviewed)}", f"{int(to_review[idc].isin(reviewed).sum())} "
                                           "dans la liste à relire"),
        ("Risques vus dans le 1er tiers", pct(ft.get("model", 0)),
         f"contre {pct(ft.get('arrival', 0))} dans l'ordre d'arrivée"),
        ("Fiabilité « Haute »", pct(high["needed_changes"]) if high else "—",
         "ont vraiment nécessité une modification"),
    ])

    # --- Next case to review ---
    pending = to_review[~to_review[idc].isin(reviewed)]
    st.subheader("Prochain dossier")
    if pending.empty:
        st.success("✅ Tous les dossiers à relire ont été traités.")
    else:
        ids = list(pending[idc].head(60))
        pick = st.session_state.get("pick")
        if pick not in ids:
            pick = ids[0]
        row = pending.set_index(idc).loc[pick]
        chips = "".join(
            f'<span class="chip">{feat_fr[f]} : <b>{row[f]:g}'
            f'{" %" if f.endswith("_pct") else ""}</b></span>' for f in cfg["features"])
        chips += "".join(f'<span class="chip">{feat_fr.get(c, c)} : <b>'
                         f'{seg_fr.get(row[c], row[c])}</b></span>'
                         for c in cfg.get("categorical", []))
        st.markdown(
            f'<div class="card"><div style="display:flex;justify-content:space-between;'
            f'align-items:center"><div><span class="muted">Rang #{int(row["rang"])}</span>'
            f'<h3 style="margin:2px 0">{pick}</h3></div><div style="text-align:right">'
            f'{badge(row["priorite"])}<div class="muted" style="margin-top:4px">'
            f'{pct(row["probabilite"])} de risque de modification</div></div></div>'
            f'{hbar(row["probabilite"], PRIO_COLOR[row["priorite"]])}'
            f'<div>{chips}</div>'
            f'<div class="why">À vérifier en priorité : <b>{row["points_de_vigilance"]}</b>'
            f'</div></div>', unsafe_allow_html=True)
        if CAN_REVIEW:
            with st.form(f"review_{pick}", clear_on_submit=True):
                note = st.text_input("Commentaire (facultatif)",
                                     placeholder="ex. clause de résiliation à revoir")
                b1, b2 = st.columns(2)
                yes = b1.form_submit_button("✏️ Modification nécessaire", type="primary",
                                            width="stretch")
                no = b2.form_submit_button("✔️ Pas de modification", width="stretch")
            if yes or no:
                try:
                    store.record_queue_review(ME, "c06", pick, bool(yes),
                                              cfg["review_permission"], note)
                    st.toast(f"Constat enregistré pour {pick}.")
                except (auth.AccessDenied, ValueError) as e:
                    st.error(str(e))
                st.session_state.pop("pick", None)
                st.rerun()
        with st.expander("Choisir un autre dossier"):
            labels = {i: f"#{int(r['rang'])} — {i} — {r['priorite']} ({pct(r['probabilite'])})"
                      for i, r in pending.head(60).set_index(idc).iterrows()}
            other = st.selectbox("Dossier", list(labels), index=ids.index(pick),
                                 format_func=labels.get, key="pick_box")
            if other != pick:
                st.session_state["pick"] = other
                st.rerun()

    # --- The whole list ---
    st.subheader("Liste complète")
    c1, c2, c3, c4 = st.columns([2.2, 2.6, 1.8, 1.3])
    bands = c1.pills("Priorité", ["Haute", "Moyenne", "Basse"], selection_mode="multi",
                     default=["Haute", "Moyenne"], key="f_prio") or []
    segs = c2.pills("Segment", list(seg_fr), selection_mode="multi",
                    format_func=seg_fr.get, key="f_seg") or []
    search = c3.text_input("Rechercher un dossier", placeholder="ex. 1858")
    hide = c4.toggle("Non relus")
    shown = q[q["priorite"].isin(bands)]
    if segs:
        shown = shown[shown["segment"].isin(segs)]
    if search:
        shown = shown[shown[idc].str.contains(search.strip(), case=False, regex=False)]
    if hide:
        shown = shown[~shown[idc].isin(reviewed)]

    def status(i):
        r = reviewed.get(i)
        return "" if not r else ("✏️ À modifier" if r["needs_change"] else "✔️ Conforme")
    st.dataframe(
        pd.DataFrame({
            "Rang": shown["rang"], "Dossier": shown[idc],
            "Priorité": shown["priorite"].map(PRIO_ICON),
            "Risque": (shown["probabilite"] * 100).round(0),
            "À vérifier en priorité": shown["points_de_vigilance"],
            "Segment": shown["segment"].map(seg_fr),
            "Relecture": shown[idc].map(status),
        }),
        hide_index=True, width="stretch", height=420,
        column_config={"Risque": st.column_config.ProgressColumn(
            "Risque de modification", min_value=0, max_value=100, format="%d %%")})
    st.caption(f"{len(shown)} dossier(s) affiché(s).")
    export = q[["rang", idc, "priorite", "probabilite", "points_de_vigilance", "segment",
                *cfg["features"]]].rename(columns={
                    "priorite": "priorité", "probabilite": "risque",
                    "points_de_vigilance": "à vérifier en priorité"})
    st.download_button("⬇️ Télécharger la liste à relire (CSV)",
                       export.round({"risque": 3}).to_csv(index=False).encode("utf-8"),
                       file_name="contrats_a_relire.csv", mime="text/csv")

    if res.manual:
        st.subheader("À relire sans classement")
        st.warning(f"{len(res.manual)} dossier(s) n'ont pas pu être classés (donnée "
                   "manquante, incohérente ou en double) : ils vont directement en relecture "
                   "manuelle, sans score inventé.")
        st.dataframe(pd.DataFrame(res.manual).rename(columns={"raisons": "Raison"}),
                     hide_index=True, width="stretch")

    # --- Learning from the reviews ---
    st.subheader("Apprendre des relectures")
    if res.n_extra:
        st.success(f"Classement recalculé avec **{res.n_extra}** constat(s) des juristes, "
                   "en plus de l'historique.")
    st.markdown('<span class="muted">Chaque constat devient un nouvel exemple. Le '
                'classement peut être recalculé avec eux ; la fiabilité reste mesurée sur '
                "l'historique officiel, pour comparer honnêtement.</span>",
                unsafe_allow_html=True)
    a, b = st.columns([1, 2])
    if a.button(f"🔁 Recalculer avec {len(reviewed)} constat(s)",
                disabled=not reviewed or not CAN_REVIEW, key="retrain_btn"):
        st.session_state["retrain"] = True
        store.log_event(ME["username"], "model.retrain", None, None,
                        {"new_labels": len(reviewed)})
        st.rerun()
    if retrain and b.button("↩️ Revenir au classement d'origine", key="reset_btn"):
        st.session_state["retrain"] = False
        st.rerun()


# --------------------------------------------------------------------------
# Page 2 — contracts read clause by clause
# --------------------------------------------------------------------------

def page_contracts():
    ctrs, checklist = contract_data()
    st.markdown('<div class="hero"><h1>Contrats analysés clause par clause</h1>'
                '<p>Ce que voit le juriste en ouvrant un dossier : chaque point de la grille '
                'de revue, avec la phrase exacte du contrat. Rien n\'est inventé.</p></div>',
                unsafe_allow_html=True)
    cid = st.selectbox("Contrat", list(ctrs),
                       format_func=lambda k: f"{k} — {ctrs[k].title} ({ctrs[k].counterparty})")
    ext = store.latest_extraction(cid)
    if ext is None:
        contracts.process_contract(ctrs[cid], checklist)
        ext = store.latest_extraction(cid)
    st.session_state.setdefault(f"opened_{ext['id']}", time.time())
    flags = store.get_discrepancies(ext["id"])
    review = store.get_review(ext["id"])
    ctr = contracts.Contract.model_validate(ext["fields"])
    found = contracts.read_contract(ctr)
    summary = contracts.summarize(ctr, found)
    problems = contracts.verify_summary(ctr, summary)

    tiles([("Contrepartie", ctr.counterparty, ctr.contract_type),
           ("Valeur annuelle", mad(ctr.annual_value), f"à partir du {ctr.start_date}"),
           ("Points à vérifier", str(len(flags)), "selon la grille du Juridique"),
           ("Valeurs incertaines", str(sum(f.status == "unclear" for f in found.values())),
            "à lire par un juriste")])

    left, right = st.columns([1.1, 1])
    with left:
        st.subheader("Résumé sourcé")
        if problems:
            st.error("Résumé bloqué : une phrase n'est pas justifiée par le contrat.")
        else:
            st.caption("✅ Chaque phrase cite sa clause ; chaque citation a été retrouvée mot "
                       "pour mot dans le contrat.")
            for ln in summary:
                src = (f'<div class="muted">{ln.clause_id} — « {ln.quote} »</div>'
                       if ln.clause_id else '<div class="muted">recherché dans tout le '
                                            'contrat, non trouvé</div>')
                st.markdown(f'<div class="card" style="padding:10px 14px">{ln.text}{src}'
                            '</div>', unsafe_allow_html=True)
    with right:
        st.subheader("Points à vérifier")
        if not flags:
            st.success("Aucun écart à la grille de revue.")
        for f in flags:
            sev = {"high": RED, "medium": ORANGE, "low": GREY}[f["severity"]]
            st.markdown(f'<div class="card" style="border-left:4px solid {sev};'
                        f'padding:10px 14px"><b>{contracts.KIND_FR[f["kind"]]}</b>'
                        + (f' <span class="muted">({f["ref"]})</span>' if f["ref"] else "")
                        + f'<div class="muted" style="margin-top:4px">{f["message"]}</div>'
                        '</div>', unsafe_allow_html=True)
        with st.expander("Grille de revue utilisée"):
            L = contracts.LABEL
            st.markdown(
                "- Clauses obligatoires : " + ", ".join(L[t] for t in checklist.required_topics)
                + f"\n- Paiement : {checklist.max_payment_days} jours maximum"
                f"\n- Préavis : {checklist.max_notice_days} jours maximum"
                f"\n- Reconduction tacite : {checklist.max_tacit_renewal_months} mois maximum"
                f"\n- Responsabilité : au moins {checklist.min_liability_cap_pct:.0f} % de la "
                "valeur annuelle\n- Tribunaux : " + ", ".join(checklist.allowed_courts)
                + "\n- À signaler : " + ", ".join(L[t] for t in checklist.flag_if_present))
        with st.expander("Texte intégral du contrat"):
            for c in ctr.clauses:
                st.markdown(f"**{c.clause_id} — {c.title}**  \n{c.text}")

    st.subheader("Décision du juriste")
    if review:
        ok = review["decision"] == "approve"
        (st.success if ok else st.error)(
            f"Contrat **{'validé' if ok else 'refusé en l’état'}** par **{review['reviewer']}**"
            + (f" — « {review['comment']} »" if review["comment"] else "") + ".")
        items = followup.contract_followups(ctr, flags, review, checklist)
        done = {h["team"]: h for h in store.handoffs(ext["id"])}
        st.markdown("**Suite à donner** — brouillons à relire ; rien n'est envoyé "
                    "automatiquement.")
        for i, fu in enumerate(items):
            state = "✅ transmis" if fu.team in done else "à transmettre"
            with st.expander(f"→ {fu.team} · {state}"):
                st.caption(fu.why)
                subject = st.text_input("Objet", fu.subject, key=f"s_{ext['id']}_{i}")
                st.text_area("Message", fu.body, height=220, key=f"b_{ext['id']}_{i}")
                if fu.team not in done and CAN_REVIEW and st.button(
                        "📤 Marquer comme transmis", key=f"h_{ext['id']}_{i}"):
                    store.record_handoff(ext["id"], "", fu.team, subject, user=ME)
                    st.rerun()
        if CAN_REVIEW and st.button("🔄 Nouvelle version du contrat reçue", key="re_ctr"):
            contracts.process_contract(ctrs[cid], checklist)
            st.rerun()
    elif not CAN_REVIEW:
        st.info("En attente d'un juriste.")
    else:
        with st.form(f"decide_{ext['id']}"):
            comment = st.text_area("Commentaire",
                                   placeholder="Obligatoire pour valider un contrat qui a "
                                               "des points à vérifier.")
            b1, b2 = st.columns(2)
            approve = b1.form_submit_button("✅ Valider", type="primary", width="stretch")
            reject = b2.form_submit_button("❌ Refuser en l'état", width="stretch")
        if approve or reject:
            if approve and flags and not comment.strip():
                st.error("Ce contrat a des points à vérifier : justifiez la validation.")
            else:
                took = time.time() - st.session_state[f"opened_{ext['id']}"]
                try:
                    store.record_review(ext["id"], "approve" if approve else "reject",
                                        comment=comment, seconds_to_decision=took, user=ME)
                except (auth.AccessDenied, ValueError) as e:
                    st.error(str(e))
                st.rerun()


# --------------------------------------------------------------------------
# Page 3 — legal assistant
# --------------------------------------------------------------------------

def page_assistant():
    st.markdown('<div class="hero"><h1>Assistant juridique</h1><p>Répond uniquement à '
                'partir des contrats, de la grille de revue, de la politique de signature et '
                'de la file, en citant la source. Il ne donne ni avis juridique ni décision.'
                '</p></div>', unsafe_allow_html=True)
    cfg, _, res = queue_result(())
    reviewed = {r["sample_id"]: r for r in store.queue_reviews("c06")}
    turns = st.session_state.setdefault("bot_turns", [])
    box = st.container()
    clicked = None
    for col, s in zip(st.columns(len(legal_bot.SUGGESTIONS)), legal_bot.SUGGESTIONS):
        if col.button(s, key=f"sg_{s}", width="stretch"):
            clicked = s
    question = st.chat_input("Votre question sur les contrats à relire…", key="bot_q") or clicked
    if question:
        r = legal_bot.ask(question, legal_corpus(), res.queue, cfg["id"], reviewed,
                          res.threshold)
        store.log_event(ME["username"], "legal_bot.question", None, None,
                        {"question": question, "kind": r.kind, "sources": r.sources})
        turns.append((question, r))
    with box:
        if not turns:
            st.caption("Choisissez un exemple ci-dessous, ou posez votre question.")
        for q, r in turns:
            with st.chat_message("user"):
                st.markdown(q)
            with st.chat_message("assistant", avatar="⚖️"):
                st.markdown(r.text)
                if r.sources:
                    st.caption("Source : " + " ; ".join(r.sources))


# --------------------------------------------------------------------------
# Page 4 — how reliable the ranking is
# --------------------------------------------------------------------------

def page_reliability():
    cfg, n_hist, res = queue_result(())
    ft = res.first_third or {}
    st.markdown('<div class="hero"><h1>Peut-on faire confiance au classement ?</h1>'
                f'<p>Mesuré sur des contrats que le modèle n\'avait jamais vus : les '
                f'{ft.get("cases", "—")} plus récents de l\'historique (données synthétiques '
                'du challenge). Les contrats à classer étant postérieurs, c\'est le test le '
                'plus proche de l\'usage réel.</p></div>', unsafe_allow_html=True)
    tiles([
        ("F1 macro — classement", f"{res.time_macro_f1:.3f}".replace(".", ","),
         "indicateur du challenge, dates récentes"),
        ("F1 macro — règle simple", f"{res.time_baseline_f1:.3f}".replace(".", ","),
         cfg["baseline_fr"]),
        ("Risques vus dans le 1er tiers", pct(ft.get("model", 0)),
         f"contre {pct(ft.get('arrival', 0))} dans l'ordre d'arrivée"),
        ("Validation croisée", f"{res.cv_macro_f1:.3f}".replace(".", ","),
         f"F1 macro sur les {n_hist} contrats de l'historique"),
    ])

    l, r = st.columns(2)
    with l:
        st.subheader("Le bon dossier au bon moment")
        st.caption(f"Part des {ft.get('needing_changes', '—')} contrats à modifier qu'on "
                   "relit dans le premier tiers de la file.")
        for name, v, c in [("Ordre d'arrivée (aujourd'hui)", ft.get("arrival", 0), GREY),
                           ("Classement proposé", ft.get("model", 0), BLUE)]:
            st.markdown(f"{name} — **{pct(v)}**{hbar(v, c)}", unsafe_allow_html=True)
    with r:
        st.subheader("Chaque niveau de priorité tient sa promesse")
        st.caption("Part des contrats de chaque niveau qui ont réellement nécessité une "
                   "modification.")
        for b in res.band_stats:
            if b["cases"]:
                st.markdown(f"{PRIO_ICON[b['band']]} — **{pct(b['needed_changes'])}** "
                            f"<span class='muted'>({b['cases']} contrats)</span>"
                            f"{hbar(b['needed_changes'], PRIO_COLOR[b['band']])}",
                            unsafe_allow_html=True)

    st.subheader("Ce qui pèse dans le classement")
    w = {k: v for k, v in res.weights.items() if "=" not in k}
    seg = {k.split("=")[1]: v for k, v in res.weights.items() if k.startswith("segment=")}
    top = max(abs(v) for v in w.values())
    for k, v in sorted(w.items(), key=lambda kv: -kv[1]):
        st.markdown(f"{cfg['features_fr'][k]}{hbar(v / top, NAVY)}", unsafe_allow_html=True)
    st.caption("Segment : " + ", ".join(
        f"{cfg['segments_fr'][s]} ({'plus' if v > 0 else 'moins'} souvent à modifier)"
        for s, v in sorted(seg.items(), key=lambda kv: -kv[1])) + ".")

    st.subheader("Comment c'est vérifié")
    st.markdown(
        f"- **Appris** sur {n_hist} contrats déjà relus (modification nécessaire : oui / non).\n"
        "- **Comparé** à quatre méthodes ; la plus simple à expliquer (régression logistique) "
        "était aussi la meilleure.\n"
        "- **Seuil de relecture** choisi sur l'historique seulement, jamais sur les contrats "
        "de test.\n"
        f"- **Référence** : la meilleure règle simple ({cfg['baseline_fr']}). Le classement "
        "doit faire mieux pour être utile.\n"
        "- **Garde-fous testés** : 14 scénarios d'erreur (donnée manquante, valeur hors "
        "domaine, donnée personnelle, panne, doublon…). Un dossier douteux part en relecture "
        "manuelle au lieu d'être classé.")
    st.subheader("Limites")
    st.markdown(
        "- Données **synthétiques** : la fiabilité sur de vrais contrats H&S reste à mesurer.\n"
        "- Environ **1 erreur sur 5** : c'est pourquoi le juriste garde la décision, et un "
        "dossier « Basse » peut quand même nécessiter une modification.\n"
        "- Le gain de temps en heures est une **hypothèse**, à mesurer en pilote.\n"
        "- Pas encore d'alerte si les nouveaux contrats deviennent très différents de "
        "l'historique.")


# --------------------------------------------------------------------------
# Page 5 — audit log
# --------------------------------------------------------------------------

def page_journal():
    st.markdown('<div class="hero"><h1>Journal</h1><p>Qui a fait quoi, et quand. Le journal '
                'est en ajout seul : aucune ligne ne peut être modifiée ni supprimée.</p>'
                '</div>', unsafe_allow_html=True)
    trail = store.audit_trail()
    kinds = st.multiselect("Filtrer", sorted({a["action"] for a in trail}),
                           format_func=action_fr)
    rows = [a for a in reversed(trail) if not kinds or a["action"] in kinds]
    st.dataframe(pd.DataFrame([{
        "Date (UTC)": a["created_at"].replace("T", " ")[:16],
        "Qui": "🤖 agent" if a["actor"] in ("agent", "system") else a["actor"],
        "Action": action_fr(a["action"]),
        "Dossier": a["set_id"] or "",
    } for a in rows]), hide_index=True, width="stretch", height=460)
    st.subheader("Rôles")
    st.dataframe(pd.DataFrame([{"Nom": u["display_name"], "Rôle": auth.role_label(u["role"])}
                               for u in people]), hide_index=True)


{"📋 File de revue": page_queue, "📄 Contrats analysés": page_contracts,
 "💬 Assistant juridique": page_assistant, "📊 Fiabilité du classement": page_reliability,
 "🗂️ Journal": page_journal}[page]()
