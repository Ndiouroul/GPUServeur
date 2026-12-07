"""Tableau de bord de l'administrateur (README §11) : Dashboard, Applications, Model Library, Datasets,
Training Studio, Inference Manager, GPU Monitor, Logs & History — plus Workshop Cloud, comptabilité,
sauvegardes et paramètres. Toute action est auditée."""
from datetime import timedelta

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import select

from ..db import Session
from ..models import (AccessLog, AuditLog, DatasetVersion, EventLog, InferenceRequest, ModelEntry, ModelVersion,
                      Task)
from ..accounting import chart
from ..utils import DomainError, utcnow
from ..services import (accounting_client, alerts, apps, backups, billing, datasets, hf, inference, instances,
                        library, provision, resources, settings, tasks, training, workshop)
from ..services.common import audit
from .auth import admin_required

bp = Blueprint("dashboard", __name__)


@bp.before_request
@admin_required
def _guard():
    return None


def _back(endpoint, **kw):
    return redirect(url_for(endpoint, **kw))


def _codes():
    return [a.code for a in apps.all_apps()]


# =========================================================================== Dashboard
@bp.route("/")
def home():
    today = utcnow().date()
    usage = billing.totals_by_app(days=1)
    return render_template("dashboard/home.html", ov=resources.overview(), inst=instances.all_instances(),
                           status=inference.status_overview(), firing=alerts.firing(),
                           running_jobs=training.jobs(limit=20), usage=usage, apps={a.id: a for a in apps.all_apps()},
                           tasks=tasks.recent(8), today=today)


@bp.route("/etat.json")
def state_json():
    """Rafraîchissement en direct du tableau de bord et du GPU Monitor (session administrateur)."""
    ov = resources.overview()
    return jsonify(gpus=ov["gpus"], vram_total_mb=ov["vram_total_mb"], vram_used_mb=ov["vram_used_mb"],
                   vram_reserved_mb=ov["vram_reserved_mb"], vram_available_mb=ov["vram_available_mb"],
                   cpu_pct=ov["cpu_pct"], ram_used_mb=ov["ram_used_mb"], ram_total_mb=ov["ram_total_mb"],
                   queue_depth=ov["queue_depth"], tasks=ov["tasks"], training_running=ov["training_running"],
                   alerts=len(alerts.firing()),
                   sampled_at=ov["sampled_at"].isoformat(timespec="seconds") if ov["sampled_at"] else None)


# =========================================================================== Applications
@bp.route("/applications", methods=["GET", "POST"])
def applications():
    created = None
    if request.method == "POST":
        a, raw = apps.register(request.form)
        created = {"app": a, "key": raw}
        flash(f"Application {a.code} enregistrée. Copiez sa clé : elle ne sera plus affichée.", "success")
    usage = billing.totals_by_app(days=30)
    return render_template("dashboard/applications.html", rows=apps.all_apps(), usage=usage, created=created,
                           SERVICES=apps.SERVICES, DEFAULT_SERVICES=apps.DEFAULT_SERVICES,
                           LIMITS=apps.DEFAULT_LIMITS)


@bp.route("/applications/<app_id>", methods=["GET", "POST"])
def application(app_id):
    a = apps.get(app_id)
    secret = None
    if request.method == "POST":
        action = request.form.get("action")
        if action == "update":
            apps.update(a, request.form)
            flash("Application mise à jour.", "success")
        elif action == "secrets":
            cb = request.form.get("callback_secret")
            ob = request.form.get("outbound_token")
            apps.set_secrets(a, cb if cb else None, ob if ob else None)
            flash("Secrets enregistrés (chiffrés).", "success")
        elif action == "generate_callback_secret":
            import secrets as _s
            secret = _s.token_urlsafe(48)
            apps.set_secrets(a, callback_secret=secret)
            flash("Secret de rappel généré : reportez-le dans YGPU_CALLBACK_SECRET de l'application.", "success")
        elif action == "new_key":
            _k, secret = apps.create_key(a, request.form.get("label") or "Clé du tableau de bord")
            flash("Nouvelle clé : copiez-la maintenant (YGPU_API_KEY de l'application).", "success")
        elif action == "revoke_key":
            apps.revoke_key(a, request.form.get("key_id"))
            flash("Clé révoquée.", "success")
        elif action in ("disable", "enable"):
            apps.set_status(a, "disabled" if action == "disable" else "active")
            flash("Statut modifié.", "success")
        elif action == "ping":
            r = apps.ping(a)
            flash(f"Application joignable : {r['path']} → HTTP {r['status']} en {r['ms']} ms.", "success")
        if not secret:
            return _back("dashboard.application", app_id=a.id)
    return render_template("dashboard/application.html", a=a, keys=apps.keys(a), revealed=secret,
                           SERVICES=apps.SERVICES, LIMITS={**apps.DEFAULT_LIMITS, **(a.limits or {})},
                           models=library.models(), usage=billing.usage(a.id, 30),
                           requests=Session.scalars(select(InferenceRequest).where(InferenceRequest.app_id == a.id)
                                                    .order_by(InferenceRequest.created_at.desc()).limit(30)).all())


# =========================================================================== Model Library
@bp.route("/modeles", methods=["GET", "POST"])
def models():
    results = None
    if request.method == "POST":
        m = library.register(request.form)
        flash(f"Modèle {m.name} enregistré. Choisissez les fichiers à télécharger.", "success")
        return _back("dashboard.model", model_id=m.id)
    q = (request.args.get("q") or "").strip()
    if q:
        try:
            results = hf.search_models(q, task=request.args.get("task") or None)
        except DomainError as exc:
            flash(str(exc), "error")
    rows = library.models(family=request.args.get("family") or None, kind=request.args.get("kind") or None,
                          include_archived=bool(request.args.get("archives")))
    return render_template("dashboard/models.html", rows=rows, results=results, q=q, FAMILIES=library.FAMILIES,
                           KINDS=library.KINDS, codes=_codes(), versions=library.versions)


@bp.route("/modeles/<model_id>", methods=["GET", "POST"])
def model(model_id):
    m = library.get(model_id)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "download":
            v, _t = library.request_download(m, request.form.get("patterns"))
            flash(f"Téléchargement de la version v{v.number} mis en file (conteneur Processing).", "success")
        elif action == "refresh":
            library.refresh_info(m)
            flash("Fiche technique actualisée depuis Hugging Face.", "success")
        elif action in ("publish", "archive_version", "ready"):
            v = library.get_version(request.form.get("version_id"))
            library.set_version_status(v, {"publish": "published", "archive_version": "archived",
                                           "ready": "ready"}[action])
            flash("Version mise à jour.", "success")
        elif action == "archive":
            library.archive(m)
            flash("Modèle archivé.", "success")
        elif action == "notes":
            m.notes = (request.form.get("notes") or "")[:4000]
            flash("Notes enregistrées.", "success")
        elif action == "export":
            v = library.get_version(request.form.get("version_id"))
            x = training.request_export(v, request.form.get("app_code"), request.form.get("format") or "safetensors",
                                        request.form.get("quantization") or "")
            flash(f"Export vers {x.app_code} mis en file.", "success")
        elif action == "evaluate":
            v = library.get_version(request.form.get("version_id"))
            dv = datasets.get_version(request.form.get("dataset_version_id"))
            training.request_evaluation(v, dv.id, request.form.get("baseline_version_id") or None)
            flash("Évaluation mise en file.", "success")
        return _back("dashboard.model", model_id=m.id)
    tree = None
    if request.args.get("fichiers") and m.hf_repo:
        try:
            tree = hf.tree(m.hf_repo, m.revision)
        except DomainError as exc:
            flash(str(exc), "error")
    vs = library.versions(m)
    return render_template("dashboard/model.html", m=m, versions=vs, tree=tree, codes=_codes(),
                           exports=[x for x in training.exports() if x.version_id in {v.id for v in vs}],
                           evaluations=[e for v in vs for e in training.evaluations(v.id)],
                           dataset_versions=datasets.ready_versions(),
                           baselines=[(mm, v) for mm in library.models(kind="base") for v in library.versions(mm)
                                      if v.status in ("ready", "evaluated", "published")],
                           dsnames={d.id: d for d in datasets.all_datasets()},
                           tasks=tasks.recent(10, m.id))


# =========================================================================== Datasets
@bp.route("/datasets", methods=["GET", "POST"])
def datasets_page():
    results = None
    if request.method == "POST":
        d = datasets.create(request.form)
        flash("Dataset créé : importez une première version.", "success")
        return _back("dashboard.dataset", dataset_id=d.id)
    q = (request.args.get("q") or "").strip()
    if q:
        try:
            results = hf.search_datasets(q)
        except DomainError as exc:
            flash(str(exc), "error")
    return render_template("dashboard/datasets.html", rows=datasets.all_datasets(request.args.get("app") or None),
                           KINDS=datasets.KINDS, codes=_codes(), versions=datasets.versions, results=results, q=q)


@bp.route("/datasets/<dataset_id>", methods=["GET", "POST"])
def dataset(dataset_id):
    d = datasets.get(dataset_id)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "upload":
            v = datasets.upload(d, request.files.get("file"), request.form)
            flash(f"Version v{v.number} importée : vérification et préparation en cours.", "success")
        elif action == "hf":
            v = datasets.import_hf(d, request.form)
            flash(f"Import Hugging Face v{v.number} mis en file.", "success")
        elif action == "rebuild":
            v = datasets.rebuild(datasets.get_version(request.form.get("version_id")), request.form)
            flash(f"Nouvelle préparation v{v.number} mise en file.", "success")
        elif action == "delete_version":
            datasets.delete_version(datasets.get_version(request.form.get("version_id")))
            flash("Version supprimée.", "success")
        return _back("dashboard.dataset", dataset_id=d.id)
    files = None
    if request.args.get("hf_repo"):
        try:
            files = hf.tree(request.args["hf_repo"], kind="datasets")
            files = [f for f in files if f["path"].rsplit(".", 1)[-1].lower() in datasets.FORMATS][:300]
        except DomainError as exc:
            flash(str(exc), "error")
    return render_template("dashboard/dataset.html", d=d, versions=datasets.versions(d), KINDS=datasets.KINDS,
                           files=files, hf_repo=request.args.get("hf_repo", ""),
                           default_split=",".join(str(x) for x in settings.section("training")["default_split"]),
                           tasks=tasks.recent(10))


# =========================================================================== Training Studio
@bp.route("/entrainements", methods=["GET", "POST"])
def trainings():
    if request.method == "POST":
        j = training.create(request.form)
        flash(f"Entraînement {j.number} créé : {j.status}" + (f" ({j.defer_reason})" if j.defer_reason else "."),
              "success" if j.status == "queued" else "info")
        return _back("dashboard.training_job", job_id=j.id)
    bases = [(m, v) for m in library.models() for v in library.versions(m)
             if v.status in ("ready", "evaluated", "published") and library.file_of(v, "weights")]
    return render_template("dashboard/trainings.html", rows=training.jobs(request.args.get("app") or None),
                           bases=bases, dataset_versions=datasets.ready_versions(),
                           dsnames={d.id: d for d in datasets.all_datasets()}, codes=_codes(),
                           METHODS=training.METHODS, D=training.DEFAULTS, PRECISIONS=training.PRECISIONS,
                           OPTIMIZERS=training.OPTIMIZERS, workers=resources.workers())


@bp.route("/entrainements/<job_id>", methods=["GET", "POST"])
def training_job(job_id):
    j = training.get(job_id)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "cancel":
            training.cancel(j)
            flash("Annulation demandée.", "success")
        elif action == "resume":
            nj = training.resume(j)
            flash(f"Reprise : {nj.number}.", "success")
            return _back("dashboard.training_job", job_id=nj.id)
        elif action == "admit":
            state = training.admit(j)
            flash(f"Admission : {state}" + (f" — {j.defer_reason}" if j.defer_reason else ""), "info")
        return _back("dashboard.training_job", job_id=j.id)
    pts = training.metrics(j)
    base = Session.get(ModelVersion, j.base_version_id)
    return render_template("dashboard/training_job.html", j=j, metrics=pts, checkpoints=training.checkpoints(j),
                           base=base, base_model=Session.get(ModelEntry, base.model_id) if base else None,
                           dv=Session.get(DatasetVersion, j.dataset_version_id),
                           result=Session.get(ModelVersion, j.result_version_id) if j.result_version_id else None,
                           evaluations=training.evaluations(j.result_version_id) if j.result_version_id else [],
                           loss_chart=chart_points([(m.step, m.loss) for m in pts if m.loss is not None]),
                           eval_chart=chart_points([(m.step, m.eval_loss) for m in pts if m.eval_loss is not None]),
                           task=Session.get(Task, j.task_id) if j.task_id else None)


def chart_points(series, width=600, height=160):
    """Polyligne SVG (pas de script ni de style en ligne) : 'x,y x,y …' + bornes."""
    if len(series) < 2:
        return None
    xs, ys = [p[0] for p in series], [float(p[1]) for p in series]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    if y1 == y0:
        y1 = y0 + 1
    if x1 == x0:
        x1 = x0 + 1
    pts = " ".join(f"{(x - x0) / (x1 - x0) * width:.1f},{height - (y - y0) / (y1 - y0) * height:.1f}"
                   for x, y in series)
    return {"points": pts, "ymin": round(y0, 4), "ymax": round(y1, 4), "xmin": x0, "xmax": x1, "w": width, "h": height}


# =========================================================================== Inference Manager
@bp.route("/inference", methods=["GET", "POST"])
def inference_page():
    if request.method == "POST" and request.form.get("action") == "cons_plan":
        report = provision.ensure()
        audit("cons_plan.applied", "settings", "cons", report=report)
        flash("Plan Cons appliqué : " + (", ".join(f"{k} {v}" for k, v in report.items()) or "rien à faire."),
              "success")
        return _back("dashboard.inference_page")
    if request.method == "POST":
        inst = instances.create(request.form)
        flash(f"Instance {inst.name} créée ({inst.vram_mb} Mo de VRAM estimés). Démarrez-la quand vous voulez.",
              "success")
        return _back("dashboard.instance", instance_id=inst.id)
    gguf_versions = [(m, v) for m in library.models() for v in library.versions(m)
                     if v.status in ("ready", "evaluated", "published") and library.file_of(v, "gguf")]
    return render_template("dashboard/inference.html", rows=instances.all_instances(), versions=gguf_versions,
                           KINDS=instances.KINDS, ENGINES=instances.ENGINES, PARAMS=instances.PARAMS, codes=_codes(),
                           status=inference.status_overview(), ov=resources.overview(),
                           stats={i.id: instances.usage_stats(i) for i in instances.all_instances()},
                           cons=provision.status(), policy=settings.section("inference"))


@bp.route("/inference/<instance_id>", methods=["GET", "POST"])
def instance(instance_id):
    inst = instances.get(instance_id)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "start":
            instances.start(inst)
            flash("Démarrage demandé : le superviseur charge le modèle.", "success")
        elif action == "stop":
            instances.stop(inst)
            flash("Arrêt demandé : la mémoire GPU sera libérée.", "success")
        elif action == "restart":
            instances.restart(inst)
            flash("Redémarrage demandé.", "success")
        elif action == "update":
            instances.update(inst, request.form)
            flash("Paramètres enregistrés.", "success")
        elif action == "assign":
            instances.assign(inst, request.form.getlist("app_codes"))
            flash("Association enregistrée.", "success")
        elif action == "delete":
            instances.delete(inst)
            flash("Instance supprimée.", "success")
            return _back("dashboard.inference_page")
        return _back("dashboard.instance", instance_id=inst.id)
    v = Session.get(ModelVersion, inst.model_version_id) if inst.model_version_id else None
    return render_template("dashboard/instance.html", inst=inst, v=v,
                           m=Session.get(ModelEntry, v.model_id) if v else None, est=instances.estimate(inst),
                           stats=instances.usage_stats(inst), stats7=instances.usage_stats(inst, 24 * 7),
                           PARAMS=instances.PARAMS, codes=_codes(), avail=resources.vram_available(inst.id),
                           requests=Session.scalars(select(InferenceRequest).where(
                               InferenceRequest.instance_id == inst.id)
                               .order_by(InferenceRequest.created_at.desc()).limit(25)).all(),
                           apps={a.id: a for a in apps.all_apps()})


# =========================================================================== GPU Monitor
@bp.route("/gpu")
def gpu():
    hours = max(1, min(int(request.args.get("h") or 24), 24 * 14))
    series = resources.gpu_series(hours)
    charts = {}
    for key, label, unit in (("util", "Utilisation GPU", "%"), ("vram", "VRAM utilisée", "%"),
                             ("temp", "Température", "°C"), ("power", "Consommation", "W")):
        pts = [(i, s[key]) for i, s in enumerate(series) if s.get(key) is not None]
        peaks_ = [(i, s[f"{key}_max"]) for i, s in enumerate(series) if s.get(f"{key}_max") is not None]
        charts[key] = {"label": label, "unit": unit, "avg": chart_points(pts), "max": chart_points(peaks_)}
    a = settings.section("alerts")
    return render_template("dashboard/gpu.html", ov=resources.overview(), charts=charts, hours=hours,
                           peaks=resources.peaks(hours), alerts=alerts.history(100), inst=instances.all_instances(),
                           thresholds=a, series_from=series[0]["at"] if series else None,
                           jobs=[j for j in training.jobs(limit=50) if j.status == "running"])


# =========================================================================== Logs & History
@bp.route("/journaux")
def logs():
    tab = request.args.get("t") or "events"
    level = request.args.get("level") or None
    source = request.args.get("source") or None
    rows = []
    if tab == "events":
        q = select(EventLog)
        if level:
            q = q.where(EventLog.level == level)
        if source:
            q = q.where(EventLog.source == source)
        rows = Session.scalars(q.order_by(EventLog.at.desc()).limit(300)).all()
    elif tab == "audit":
        rows = Session.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(300)).all()
    elif tab == "access":
        q = select(AccessLog)
        if source:
            q = q.where(AccessLog.principal == source)
        if level == "error":
            q = q.where(AccessLog.status >= 400)
        rows = Session.scalars(q.order_by(AccessLog.at.desc()).limit(300)).all()
    elif tab == "requests":
        q = select(InferenceRequest)
        if level:
            q = q.where(InferenceRequest.status == level)
        rows = Session.scalars(q.order_by(InferenceRequest.created_at.desc()).limit(300)).all()
    elif tab == "tasks":
        rows = tasks.recent(300)
    elif tab == "trainings":
        rows = training.jobs(limit=300)
    sources = Session.scalars(select(EventLog.source).distinct()).all()
    return render_template("dashboard/logs.html", tab=tab, rows=rows, level=level, source=source, sources=sources,
                           apps={a.id: a for a in apps.all_apps()}, LABELS=tasks.LABELS)


@bp.route("/taches/<task_id>/annuler", methods=["POST"])
def task_cancel(task_id):
    tasks.cancel(tasks.get(task_id))
    audit("task.cancel", "task", task_id)
    flash("Annulation demandée.", "success")
    ref = request.referrer
    return redirect(ref if ref and ref.startswith(request.host_url) else url_for("dashboard.logs", t="tasks"))


# =========================================================================== ordinateurs internes (application desktop)
@bp.route("/workshop", methods=["GET", "POST"])
def workshop_page():
    revealed = None
    if request.method == "POST":
        action = request.form.get("action")
        if action == "enroll":
            n, revealed = workshop.enroll(request.form)
            flash(f"Ordinateur « {n.name} » ajouté : saisissez ce jeton dans l'application desktop (affiché une seule fois).",
                  "success")
        else:
            n = workshop.get(request.form.get("node_id"))
            if action == "update":
                workshop.update(n, request.form)
                flash("Capacités enregistrées.", "success")
            else:
                workshop.set_status(n, request.form.get("status"))
                flash("Ordinateur mis à jour.", "success")
        if not revealed:
            return _back("dashboard.workshop_page")
    cfg = settings.section("workshop")
    limit = utcnow() - timedelta(seconds=int(cfg["online_seconds"]))
    return render_template("dashboard/workshop.html", nodes=workshop.nodes(), online=limit, cfg=cfg,
                           stats=workshop.overview(), CAPS=workshop.CAPABILITIES, revealed=revealed)


# =========================================================================== comptabilité
@bp.route("/comptabilite", methods=["GET", "POST"])
def accounting():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "entry":
            billing.record(request.form)
            flash("Opération enregistrée : elle sera comptabilisée par le service comptable.", "success")
        elif action == "close":
            accounting_client.call("close", {"day": request.form.get("day")})
            flash("Journée clôturée.", "success")
        elif action == "integrity":
            res = accounting_client.call("integrity")
            n = len(res.get("problems") or [])
            flash("Intégrité vérifiée : aucune anomalie." if not n else f"{n} problème(s) d'intégrité détecté(s).",
                  "success" if not n else "error")
        elif action == "reverse":
            accounting_client.call("reverse", {"seq": request.form.get("seq"), "reason": request.form.get("reason")})
            flash("Contre-passation enregistrée.", "success")
        elif action == "resolve":
            accounting_client.call("resolve", {"id": request.form.get("anomaly_id"),
                                               "status": request.form.get("status") or "justified",
                                               "resolution": request.form.get("resolution")})
            flash("Anomalie traitée.", "success")
        return _back("dashboard.accounting", start=request.form.get("start") or None, end=request.form.get("end") or None)
    params = {k: request.args.get(k) for k in ("start", "end", "scope_id") if request.args.get(k)}
    data = accounting_client.call("dashboard", params)
    journal = accounting_client.call("journal", {"limit": 100, **{k: v for k, v in params.items() if k == "scope_id"}})
    report = accounting_client.call("report", {**params, "group_by": "scope_id"})
    return render_template("dashboard/accounting.html", data=data, journal=journal.get("entries", []), report=report,
                           anomalies=accounting_client.call("anomalies").get("anomalies", []),
                           closures=accounting_client.call("closures").get("closures", []), params=params,
                           MANUAL=billing.MANUAL, SOURCES=chart.SOURCES, CATEGORIES=chart.EXPENSE_CATEGORIES,
                           codes=_codes(), usage=billing.totals_by_app(30), apps={a.id: a for a in apps.all_apps()})


# =========================================================================== sauvegardes et paramètres
@bp.route("/sauvegardes", methods=["GET", "POST"])
def backups_page():
    if request.method == "POST":
        if request.form.get("action") == "run":
            done = backups.run()
            ok = sum(1 for b in done if b.status == "completed")
            flash(f"{ok} sauvegarde(s) réussie(s) sur {len(done)}.", "success" if ok == len(done) else "error")
        elif request.form.get("action") == "verify_accounting":
            res = accounting_client.call("backups", {"verify": request.form.get("name")})
            flash("Sauvegarde comptable intègre." if res.get("verified") else "Sauvegarde comptable altérée !",
                  "success" if res.get("verified") else "error")
        elif request.form.get("action") == "verify":
            from ..models import Backup
            b = Session.get(Backup, request.form.get("backup_id") or "")
            if not b:
                raise DomainError("Sauvegarde introuvable.")
            flash("Sauvegarde intègre." if backups.verify(b) else "Sauvegarde altérée !",
                  "success" if b.verified else "error")
        return _back("dashboard.backups_page")
    try:
        acc = accounting_client.call("backups")
    except DomainError as exc:
        acc = {"backups": [], "enabled": False, "error": str(exc)}
    return render_template("dashboard/backups.html", rows=backups.recent(), cfg=settings.section("backups"),
                           restore=backups.restore_command, acc=acc)


@bp.route("/parametres", methods=["GET", "POST"])
def settings_page():
    if request.method == "POST":
        row = settings.update(request.form, request.form.get("reason"))
        flash(f"Paramètres enregistrés (version {row.number})." if row else "Aucun changement.", "success")
        return _back("dashboard.settings_page")
    return render_template("dashboard/settings.html", cfg=settings.current(), history=settings.history(),
                           DEFAULTS=settings.DEFAULTS)
