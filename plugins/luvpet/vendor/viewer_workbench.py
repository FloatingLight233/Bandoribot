"""Index the portable Cubism controls already present in a ViewerEX graph."""

from hashlib import sha256
import json
from pathlib import PurePosixPath
import re
from urllib.parse import quote


MAX_DRAG_CONTROLLERS = 256


def field(row, key, legacy=None):
    return row.get(key, row.get(legacy or key.lower()))


def flag(kind, *parts):
    key = json.dumps(parts, ensure_ascii=False).encode("utf-8", errors="surrogatepass")
    return f"viewer-{kind}-{sha256(key).hexdigest()[:24]}"


def label(value, default):
    return (value.strip()[:150] or default) if isinstance(value, str) else default


def duration(row, default):
    value = field(row, "MotionDuration", "motion_duration")
    if type(value) not in (int, float) or not 0 < value <= 120000:
        return default
    return value / 1000


def automatic_motion_group(group, modern):
    if re.fullmatch(r"start(?:#[1-9]\d*)?", group, re.I):
        return True
    idle = re.fullmatch(r"idle(?:#([1-9]\d*))?", group, re.I)
    if idle:
        return len(idle[1] or "") <= 2 and int(idle[1] or 0) <= 31
    tick = re.fullmatch(r"tick(?:_?(\d{1,2}))?", group, re.I)
    if tick:
        return 1 <= int(tick[1] or 1) <= 60
    leave_prefix = "leave" if modern else "leave_"
    return bool(re.fullmatch(leave_prefix + r"[0-9]+_[0-9]+_[0-9]+", group, re.I))


def motion_triggers(models, key):
    """Index where each event is invoked in the original ViewerEX model."""
    model = models[key]
    identities = {record["id"]: name for name, record in models.items() if record["id"]}
    overlay = identities.get(model["id"] + "_hits") if model["id"] else None

    def normalize(value):
        return re.sub(r"#\d+$", "", re.sub(r"[\s_-]", "", str(value or "").lower()))

    def route(record, name):
        return next((group for group in record["groups"] if normalize(group) == name), None)

    pending = []
    source_key = overlay or key
    source = models[source_key]
    areas = [area for area in source.get("areas", [])[:128]
             if isinstance(area, dict) and isinstance(field(area, "Id"), str)]
    for area in areas:
        name = normalize(field(area, "Name"))
        event = field(area, "Motion") or route(source, "tap" + name) or route(source, name)
        pending.append((source_key, event, "tap"))
    pending.append((key, route(model, "tap") or (not areas and route(model, "tapbody")), "tap"))

    for owner in filter(None, (key, overlay)):
        record = models[owner]
        for row in record.get("dragParams", [])[:MAX_DRAG_CONTROLLERS]:
            if not isinstance(row, dict) or not field(row, "Id") or not (field(row, "HitArea", "hit_area") or field(row, "Name")):
                continue
            trigger = {"0": "drag", "1": "swipe", "2": "hold"}.get(str(field(row, "Type") or 0))
            if trigger:
                for event, legacy in (("BeginMtn", "begin_mtn"), ("EndMtn", "end_mtn"),
                                      ("MinMtn", "min_mtn"), ("MaxMtn", "max_mtn")):
                    pending.append((key, field(row, event, legacy), trigger))
        for rows in record["groups"].values():
            for row in (rows[:512] if isinstance(rows, list) else []):
                choices = field(row, "Choices") if isinstance(row, dict) else None
                for choice in (choices[:32] if isinstance(choices, list) else []):
                    if isinstance(choice, dict):
                        pending.append((owner, field(choice, "NextMtn", "next_mtn"), "menu"))

    controllers = model.get("controllers", {})
    for name, legacy in (("ParamTrigger", "param_trigger"), ("AreaTrigger", "area_trigger")):
        config = field(controllers, name, legacy)
        if isinstance(config, dict) and field(config, "Enabled") is False:
            continue
        items = field(config, "Items") if isinstance(config, dict) else config
        for item in (items[:64] if isinstance(items, list) else []):
            if not isinstance(item, dict) or field(item, "Enabled") is False:
                continue
            if name == "ParamTrigger" and (field(item, "Id") or field(item, "Parameter")):
                values = field(item, "Items") or field(item, "TriggerValues", "trigger_values")
                if isinstance(values, list):
                    pending.extend((key, field(rule, "Motion"), "parameter") for rule in values[:64] if isinstance(rule, dict))
            if name == "AreaTrigger" and field(item, "TargetArea", "target_area") and field(item, "TriggerAreas", "trigger_areas"):
                pending.append((key, field(item, "EnterMtn", "enter_mtn"), "area"))
                pending.append((key, field(item, "ExitMtn", "exit_mtn"), "area"))

    indexed, seen = {}, set()
    group_names = {name: {group.lower(): group for group in record["groups"]} for name, record in models.items()}
    while pending:
        owner, event, trigger = pending.pop()
        if not isinstance(event, str) or not event.strip():
            continue
        event = event.strip().lower()
        visit = (owner, event, trigger)
        if visit in seen:
            continue
        seen.add(visit)
        group = group_names[owner].get(event)
        selector = ""
        if group is None:
            base, _, selector = event.partition(":")
            group = group_names[owner].get(base.strip())
        rows = models[owner]["groups"].get(group)
        if not isinstance(rows, list):
            continue
        for index, row in enumerate(rows[:512]):
            if not isinstance(row, dict) or (selector and str(field(row, "Name") or "").lower() != selector.strip()):
                continue
            if owner == key:
                indexed.setdefault((group, index), set()).add(trigger)
            pending.append((owner, field(row, "NextMtn", "next_mtn"), trigger))
            for field_name, legacy in (("Command", "command"), ("PostCommand", "post_command")):
                command = field(row, field_name, legacy)
                if not isinstance(command, str):
                    continue
                for step in command.split(";", 128)[:128]:
                    match = re.fullmatch(r"\s*start_mtn\s+(\S+)(?:\s+(.+?))?\s*", step)
                    if match:
                        target, group_ref = match.groups()
                        target_owner = (identities.get(target) or models[owner].get("links", {}).get(target)) if group_ref else owner
                        if target_owner in models:
                            pending.append((target_owner, group_ref or target, trigger))

    order = ("tap", "swipe", "drag", "hold", "menu", "parameter", "area")
    return {event: [kind for kind in order if kind in types] for event, types in indexed.items()}


def expression_type(path):
    limit = 1024 * 1024
    try:
        with path.open("rb") as stream:
            content = stream.read(limit + 1)
        data = json.loads(content) if len(content) <= limit else None
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("params"), list):
        return ".exp.json"
    parameters = data.get("Parameters")
    if isinstance(parameters, list) and (data.get("Type") == "Live2D Expression" or
            parameters and all(isinstance(parameter, dict) and {"Id", "Value"} <= parameter.keys()
                               for parameter in parameters)):
        return ".exp3.json"
    return None


def preview_model(model, role_id):
    def url(path):
        return f"/assets/{role_id}/{quote(path, safe='/')}"

    refs = {key: [url(path) for path in value] if isinstance(value, list) else url(value)
            for key, value in model["model"].items()}
    return {"Version": 3, "FileReferences": refs} if model["modern"] else refs


def attached_costumes(root, models):
    for group, rows in root["groups"].items():
        if group.lower() != "restore_costume" or not isinstance(rows, list):
            continue
        routes = {}
        for row in rows[:512]:
            if not isinstance(row, dict):
                continue
            command = field(row, "Command")
            rules = field(row, "VarFloats", "var_floats")
            if not isinstance(command, str) or not isinstance(rules, list):
                continue
            child = re.fullmatch(r"\s*add_submodel\s+(\S+)\s+-?[0-9]+\s*;?\s*", command)
            key = root["links"].get(child[1]) if child else None
            if key not in models or not field(models[key]["model"], "Textures"):
                continue
            for rule in rules:
                if not isinstance(rule, dict) or field(rule, "Name") != "selected_costume" or field(rule, "Type") != 0:
                    continue
                code = field(rule, "Code")
                number = re.fullmatch(r"equal ([1-9][0-9]{0,5})", code) if isinstance(code, str) else None
                if number:
                    routes[int(number[1])] = key
        if len(routes) > 1 and len(set(routes.values())) == len(routes):
            return sorted(routes.items())
    return []


def catalog_controls(descriptor, catalog, directory):
    models = descriptor["models"]
    initial = descriptor["initial"]
    root_key = descriptor["root"]
    root = models[root_key]
    root_id = root["id"]
    outfits = [(0, initial)]
    attached = []
    if "l2d_carrier_" in root_id:
        prefix = root_id + "_costume_"
        for key, model in models.items():
            if key == initial or not model["id"].startswith(prefix):
                continue
            number = model["id"][len(prefix):]
            if re.fullmatch(r"[0-9]{1,6}", number) and field(model["model"], "Textures"):
                outfits.append((int(number), key))
        outfits.sort()
    elif initial == root_key:
        attached = attached_costumes(root, models)
        outfits = attached or outfits

    costumes = []
    previews = {}
    voices = []
    expression_types = {}
    for number, key in outfits:
        model = models[key]
        if not field(model["model"], "Textures") or model["model"].get("type") == 9:
            continue
        costume_id = len(costumes) + 1
        if not number and model["id"].startswith(root_id + "_costume_"):
            suffix = model["id"].rsplit("_", 1)[-1]
            if re.fullmatch(r"[0-9]{1,6}", suffix):
                number = int(suffix)
        costume = {**catalog["costumes"][0], "id": costume_id,
                   "name": f"衣装 {number or costume_id}" if len(outfits) > 1 else catalog["name"],
                   "cubism3": model["modern"], "viewerKey": root_key if attached else key,
                   "flag": flag("costume", key),
                   "actions": [], "expressions": []}
        if attached:
            costume.update(viewerActor=key, viewerCostumeNumber=number)
        costumes.append(costume)
        previews[costume_id] = preview_model(model, catalog["id"])
        assets = model["resources"]
        triggers = motion_triggers(models, key)
        for group, rows in model["groups"].items():
            if not isinstance(rows, list):
                continue
            route = re.sub(r"[\s_-]+", "", group.casefold()).split("#", 1)[0]
            automatic = automatic_motion_group(group, model["modern"])
            for index, row in enumerate(rows[:512]):
                if not isinstance(row, dict):
                    continue
                name = label(field(row, "Name"), group if len(rows) == 1 else f"{group} · {index + 1:02}")
                motion = field(row, "File")
                if not automatic and isinstance(motion, str) and motion in assets:
                    actions = costume["actions"]
                    actions.append({"id": len(actions) + 1, "name": name,
                                    "flag": flag("action", key, group, index), "duration": duration(row, 4),
                                    "category": route.removeprefix("uimotion") if route in
                                    {"uimotionbody", "uimotionleft", "uimotionright"} else "other",
                                    "triggerTypes": triggers.get((group, index), []),
                                    "viewerEvent": {"group": group, "index": index}})
                sound = field(row, "Sound")
                if isinstance(sound, str) and sound in assets:
                    caption = field(row, "Text")
                    caption = caption[:1000] if isinstance(caption, str) else ""
                    caption = re.sub(r"</?(?:size|color|b|i)[^>]*>", "", caption, flags=re.I).replace("{$br}", "\n")
                    voices.append({"id": len(voices) + 1, "name": name, "costumeIds": [costume_id],
                                   "flag": flag("voice", key, group, index), "duration": duration(row, 4),
                                   "file": assets[sound], "caption": caption})
        seen_expressions = set()
        expected_expression_type = ".exp3.json" if model["modern"] else ".exp.json"
        for row in model["expressions"][:512]:
            if not isinstance(row, dict):
                continue
            file = field(row, "File")
            if not isinstance(file, str) or file not in assets:
                continue
            resource = assets[file]
            if resource not in expression_types:
                expression_types[resource] = expression_type(directory / resource)
            if expression_types[resource] != expected_expression_type:
                continue
            expression = field(row, "Name") or resource
            if not isinstance(expression, str) or expression in seen_expressions:
                continue
            seen_expressions.add(expression)
            expressions = costume["expressions"]
            expressions.append({"id": len(expressions) + 1, "name": label(field(row, "Name"), PurePosixPath(file).stem),
                                "flag": flag("expression", key, expression), "viewerExpression": expression,
                                "fileType": expected_expression_type})

    if costumes and (len(costumes) > 1 or voices or any(c["actions"] or c["expressions"] for c in costumes)):
        catalog.update(renderOnly=False, viewerWorkbench=True, costumes=costumes, voices=voices)
        return previews
    return None
