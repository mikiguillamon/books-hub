"""Form contract for the reader panel and the private operator."""

from src.library.ledger import require
from src.library.wishes import Wishlist

from .registry import REGISTRY, Config

ADMIN = {"provider_save", "provider_clear", "provider_test"}
READER = {"preferences", "wish_add", "wish_remove", "discover", "poll", "stop_search"}


def selections(form, name):
    return [v for v in form.getlist(name) if v]


def search_context(lib, owner, settings=None):
    if settings is None:
        settings = lib.manager.registry.settings(lib.catalog(owner)._sources)
    verified_accounts = (
        {d["account_label"] for d in lib.devices(owner) if d["enabled"] and d["verified"]}
        if lib.mailer.enabled
        else set()
    )
    return dict(
        provider_labels={
            n: REGISTRY[cfg.kind].label if n == cfg.kind else n
            for n, (cfg, *_) in settings.items()
            if cfg.enabled
        },
        has_acquisition=any(cfg.enabled and cfg.acquire for cfg, *_ in settings.values()),
        can_wish=True,
        kindle_ready=len(verified_accounts) == 1,
    )


def context(lib, owner, admin):
    manager = lib.manager
    settings = manager.registry.settings(lib.catalog(owner)._sources)
    wishes = Wishlist(lib)
    ctx = dict(
        **search_context(lib, owner, settings),
        scheduled=[n for n, (cfg, *_) in settings.items() if cfg.enabled and cfg.scheduled],
        wishes=wishes.entries(owner),
        languages=",".join(wishes.preferences(owner)),
    )
    if admin:
        ctx.update(
            settings=settings,
            manifests=REGISTRY,
            stats=manager.metrics(),
            has_key=bool(manager.registry.cipher),
        )
    return ctx


def administer(lib, owner, form):
    cat = lib.catalog(owner)
    manager = lib.manager
    name = form["name"]
    if form["action"] == "provider_save":
        values = {k: form[k].strip() for k in Config.model_fields if k in form}
        values.update({k: form.get(k) == "on" for k in ("enabled", "scheduled", "acquire")})
        cfg = Config(**values)
        manager.registry.save(
            owner, cfg, cat._sources, form.get("credential", ""), form.get("revision", "")
        )
        manager.clear(name)
        return
    require(name in manager.registry.settings(cat._sources))
    manager.clear(name)
    if form["action"] == "provider_test":
        active = manager.sources(cat)
        require(name in active, "provider_disabled")
        source, cfg, _ = active[name]
        if cfg.kind == "direct":
            require(cfg.acquire, "rights_required")
            from src.library.edition import prepare_edition

            manager.call(
                name, lambda: prepare_edition(source.fetch(cfg.endpoint, file=True), {}, lib.limit)
            )
            return dict(probe=1)
        result = manager.start(cat, form.get("query") or "Cervantes", names=[name]).result(True)
        require(not result["unavailable"], "provider_unavailable")
        return dict(probe=len(result["items"]))


def reader_action(lib, owner, form):
    cat = lib.catalog(owner)
    wishes = Wishlist(lib)
    action = form["action"]
    if action == "preferences":
        wishes.preferences(owner, form["languages"])
    elif action == "wish_add":
        targets = selections(form, "destinations")
        if form.get("library_only"):
            targets = []
        elif not targets:
            targets = lib.default_delivery(owner, int(form["library_id"]))
        wishes.add(
            owner,
            form["query"],
            int(form["library_id"]),
            isbn=form.get("isbn", ""),
            langs=form.get("languages", ""),
            formats=form.get("formats", "epub"),
            names=selections(form, "providers"),
            auto=form.get("auto") == "on",
            destinations=targets,
            external_id=form.get("external_id", ""),
        )
    elif action == "wish_remove":
        wishes.remove(owner, form["id"])
    elif action in ("poll", "stop_search"):
        return lib.manager.poll(owner, form["id"], action == "stop_search")
    else:
        query = form["query"].strip()
        task = lib.manager.start(
            cat,
            query,
            form.get("language", ""),
            selections(form, "formats"),
            int(form.get("cursor", "0")),
            names=selections(form, "providers"),
            preferences=wishes.preferences(owner),
            edition=form.get("edition", "").strip(),
            availability=form.get("availability", ""),
        )
        if action == "discover":
            return {"id": lib.manager.remember(task)}
        return dict(query=query, results=task.result(True))
