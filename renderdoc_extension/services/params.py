def as_int(name, value, default=None):
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError("%s must be an integer, got %r" % (name, value))
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError("%s must be an integer, got %r" % (name, value))


def as_float(name, value, default=None):
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError("%s must be a number, got %r" % (name, value))
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError("%s must be a number, got %r" % (name, value))


def as_bool(name, value, default=False):
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off"):
        return False
    raise ValueError("%s must be true or false, got %r" % (name, value))


def as_str(value, default=None):
    if value is None:
        return default
    text = str(value)
    return text if text.strip() else default


def selection(meshes, event_ids):
    if isinstance(meshes, str):
        meshes = meshes.split(",")
    meshes = [str(m).strip() for m in (meshes or []) if m is not None and str(m).strip()]
    if isinstance(event_ids, (int, str)) and not isinstance(event_ids, bool):
        event_ids = str(event_ids).split(",")
    ids = []
    for e in event_ids or []:
        if isinstance(e, str):
            e = e.strip()
            if not e:
                continue
        ids.append(as_int("event_ids", e))
    if bool(meshes) == bool(ids):
        raise ValueError("pass exactly one of meshes or event_ids")
    return meshes, ids
