"""Resolve the first explicit publication choice without changing a run snapshot."""


def publication_configured(snapshot):
    if "deliveryConfiguredAtFreeze" in snapshot:
        return snapshot["deliveryConfiguredAtFreeze"] is True
    config = snapshot["config"]
    return not (config.get("delivery") == {"mode": "online", "requiresReadback": True}
                and config.get("bugPublisher") == {"provider": "none", "enabled": False})


def resolve_publication(snapshot, manifest):
    config = snapshot["config"]
    publication = manifest.get("publication", {})
    if not publication_configured(snapshot) and "delivery" in publication and "bugPublisher" in publication:
        config = {**config, "delivery": publication["delivery"], "bugPublisher": publication["bugPublisher"]}
    if not config.get("bugPublisher", {}).get("localFormat") and publication.get("localFormat"):
        config = {**config, "bugPublisher": {**config.get("bugPublisher", {}), "localFormat": publication["localFormat"]}}
    return config
