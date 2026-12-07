"""Import local ViewerEX models and declarative interaction data."""

import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
from zipfile import BadZipFile, ZipFile, ZIP_STORED

from .role_package import MAX_BYTES, folder_file, safe_parts


META = hashlib.md5(b"config.mlve").hexdigest()
JSON_LIMIT = 12 * 1024**2
CHUNK = 1024 * 1024
RESOURCE_TOKEN = r"((?:\\ |[^\s;])+)"
START_SUBMODEL = re.compile(r"(?:^|;)\s*add_submodel\s+" + RESOURCE_TOKEN)
MODEL_LINK = re.compile(r"(?:^|;)\s*(?:add_submodel|change_cos|change_model)\s+" + RESOURCE_TOKEN)
START_TEXTURE = re.compile(r"(?:^|;)\s*replace_tex\s+(\d{1,5})\s+" + RESOURCE_TOKEN)
SET_EXPRESSION = re.compile(r"(?:^|;)\s*set_exp\s+" + RESOURCE_TOKEN)


def configuration_member(name):
    return any(part.casefold() in {"lovepetconfig", "lovepetcontrol"}
               for part in name.replace("\\", "/").split("/")[:-1])


def members(archive, *, native_only=False):
    result = {}
    seen = set()
    for member in archive.infolist():
        if native_only and configuration_member(member.filename):
            continue
        name = member.filename.removesuffix("/")
        safe_parts(name)
        if member.is_dir():
            continue
        key = name.casefold()
        if key in seen or len(seen) >= 20000:
            raise ValueError("模型包包含重复或过多的文件")
        seen.add(key)
        result[name] = member
    return result


def reference(value):
    if not isinstance(value, str) or not value:
        raise ValueError("模型包包含无效的资源引用")
    return "/".join(safe_parts(value.replace("\\", "/").removeprefix("./")))


def json_data(data):
    value = json.loads(data.decode("utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("模型包的配置格式无效")
    return value


def archive_json(archive, member):
    if member.file_size > JSON_LIMIT:
        raise ValueError("模型包配置过大")
    return json_data(archive.read(member))


def is_workshop_zip(source):
    with ZipFile(source) as archive:
        names = archive.namelist()
        return any(name.endswith(".lpk") for name in names) and any(
            name.endswith(("LovePetConfig/manifest.json", "LovePetControl/manifest.json")) for name in names)


def workshop_entries(archive, *, native_only=False):
    files = members(archive, native_only=native_only)
    indexes = [path for path in files if PurePosixPath(path).name == "config.json" and not configuration_member(path)]
    if "config.json" in files:
        indexes = ["config.json"]
    if len(indexes) != 1:
        raise ValueError("WPK 缺少唯一的创意工坊模型配置")
    index = indexes[0]
    config = archive_json(archive, files[index])
    name = reference(config.get("lpkFile"))
    prefix = index.removesuffix("config.json")
    member = files.get(prefix + name) or files.get(name)
    if member is None or not name.lower().endswith(".lpk") or member.file_size > MAX_BYTES:
        raise ValueError("WPK 缺少有效的 LPK 模型文件")
    return files, index, prefix, config, member


def write_workshop_export(source, target, include_config):
    folder = target.parent
    with tempfile.TemporaryDirectory(dir=folder) as temporary:
        staged = Path(temporary) / "model.wpk"
        with ZipFile(source) as archive, ZipFile(staged, "w", compression=ZIP_STORED) as out:
            files, index, prefix, config, nested = workshop_entries(archive, native_only=not include_config)
            cover = prefix + reference(config["previewFile"]) if config.get("previewFile") else None
            sequence = dict.fromkeys((cover, nested.filename, index, *files))
            wrapper = ""
            if not prefix:
                candidates = (str(config.get("fileId") or ""), PurePosixPath(nested.filename).stem)
                item = next((value for value in candidates if re.fullmatch(r"[0-9]{1,20}", value)), "")
                if item:
                    wrapper = item + "/"
            if sum(files[name].file_size for name in sequence if name in files) > MAX_BYTES:
                raise ValueError("工坊包超过 2 GB")
            for name in sequence:
                if name not in files or not include_config and name.startswith((prefix + "LovePetConfig/", prefix + "LovePetControl/")):
                    continue
                with archive.open(files[name]) as input_file, out.open(wrapper + name, "w") as output_file:
                    shutil.copyfileobj(input_file, output_file, CHUNK)
        staged.replace(target)


def write_lpk_export(source, target, include_config):
    with tempfile.TemporaryDirectory(dir=target.parent) as temporary:
        staged = Path(temporary) / "model.lpk"
        with ZipFile(source) as archive, ZipFile(staged, "w") as out:
            files = members(archive, native_only=not include_config)
            config = files.get(META) or files.get("config.mlve")
            if config is None or sum(member.file_size for member in files.values()) > MAX_BYTES:
                raise ValueError("LPK 缺少模型索引或超过 2 GB")
            metadata = archive_json(archive, config)
            decode = metadata.get("type") == "STM_1_0"
            mask_for = packed_resources(source, metadata, None)
            if decode:
                first = next(iter(entry_names(metadata, files)), None)
                if first and not mask_for(first):
                    with archive.open(files[first]) as model:
                        if not model.read(1024).lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"{"):
                            zero = member_mask("")
                            mask_for = lambda _: zero
                metadata.update(type="STD2_0", encrypt="false")
                out.writestr(config.filename, json.dumps(metadata, ensure_ascii=False).encode("utf-8"))
            for name, member in files.items():
                if decode and name == config.filename:
                    continue
                with archive.open(member) as input_file, out.open(name, "w") as output_file:
                    if decode:
                        mask = mask_for(name)
                        for chunk in iter(lambda: input_file.read(CHUNK), b""):
                            output_file.write(decode_chunk(chunk, mask))
                    else:
                        shutil.copyfileobj(input_file, output_file, CHUNK)
        staged.replace(target)


def read_workshop_extension(archive, files, index, prefix, nested, destination):
    dirs = [prefix + name + "/" for name in ("LovePetConfig", "LovePetControl")]
    profile = prefix + "LovePetConfig/profile/"
    extension = {name for name in files if not name.startswith(profile)}
    control = [directory for directory in dirs if any(name.startswith(directory) for name in extension)]
    if not control:
        return {}, {}
    if len(control) != 1:
        raise ValueError("工坊包有两份 LuvPet 配置")
    directory = control[0]
    manifest_path = directory + "manifest.json"
    catalog_path = directory + "catalog.json"
    manifest = archive_json(archive, files[manifest_path])
    if manifest.get("format") != "bandorilovepet-role" or manifest.get("version") != 4:
        # Older desktop bundles may include a historical control directory.
        return {}, {}
    catalog = archive_json(archive, files[catalog_path])
    if "name" in catalog and (not isinstance(catalog["name"], str) or not catalog["name"].strip()):
        raise ValueError("工坊扩展名称无效")
    with archive.open(nested) as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != manifest.get("lpk_sha256"):
            raise ValueError("工坊模型哈希不匹配")
    hashes = manifest["files_sha256"]
    location = directory[len(prefix):]
    if hashlib.sha256(archive.read(files[index])).hexdigest() != manifest.get("config_sha256"):
        raise ValueError("工坊配置哈希不匹配")
    names = {"catalog.json"}
    layer_files = {}
    layers = catalog.get("layers", [])
    if not isinstance(layers, list) or len(layers) > 24:
        raise ValueError("工坊图层数量无效")
    ids = set()
    limits = {"x": (-2, 3), "y": (-2, 3), "width": (.01, 3), "rotation": (-180, 180), "opacity": (0, 1)}
    for layer in layers:
        asset = layer["asset"]
        if (not re.fullmatch(r"assets/layers/[a-zA-Z0-9_-]{1,64}\.(?:png|jpe?g|webp)", asset)
                or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", layer["id"]) or layer["id"] in ids
                or layer["plane"] not in ("front", "behind") or type(layer["visible"]) is not bool
                or any(type(layer[key]) not in (int, float) or not low <= layer[key] <= high for key, (low, high) in limits.items())):
            raise ValueError("工坊图层字段无效")
        ids.add(layer["id"])
        names.add(asset)
        layer_files.setdefault(asset, "lp-layer-" + Path(asset).name)
        layer["asset"] = layer_files[asset]
    overrides = catalog.get("overrides", {})
    if not isinstance(overrides, dict) or len(overrides) > 32 or len(set(overrides.values())) != len(overrides):
        raise ValueError("工坊替换字段无效")
    replacement_files = {}
    for key, file in overrides.items():
        if (reference(key) != key or key in (META, "config.mlve")
                or not re.fullmatch(r"assets/overrides/[a-zA-Z0-9_-]{1,64}\.(?:png|jpe?g|webp|json|mtn|moc3?|wav|mp3|m4a|ogg|flac)", file)):
            raise ValueError("工坊替换路径无效")
        names.add(file)
        replacement_files[file] = "lp-override-" + Path(file).name
    if (set(hashes) != {location + name for name in names}
            or {name for name in extension if name.startswith(directory)} != {manifest_path, *(directory + name for name in names)}):
        raise ValueError("工坊扩展清单与素材不一致")
    for assets, limit in ((layer_files, 8 * 1024**2), (replacement_files, 64 * 1024**2)):
        if any(not 0 < files[directory + name].file_size <= limit for name in assets) or sum(files[directory + name].file_size for name in assets) > limit * 4:
            raise ValueError("工坊扩展素材超过大小限制")
    for name in names:
        with archive.open(files[directory + name]) as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != hashes[location + name]:
                raise ValueError("工坊扩展素材校验失败")
        target = layer_files.get(name) or replacement_files.get(name)
        if target:
            with archive.open(files[directory + name]) as source, (destination / target).open("xb") as output:
                shutil.copyfileobj(source, output, CHUNK)
    return catalog, {member: destination / replacement_files[file] for member, file in overrides.items()}


def wpk_preview(source, destination):
    if source.stat().st_size > MAX_BYTES:
        raise ValueError("模型包超过 2 GB")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary, ZipFile(source) as archive:
        _, index, prefix, config, member = workshop_entries(archive, native_only=True)
        working = Path(temporary)
        embedded = working / "embedded.lpk"
        with archive.open(member) as packed, embedded.open("xb") as output:
            shutil.copyfileobj(packed, output, CHUNK)

        if any(configuration_member(name) for name in archive.namelist()):
            configured = working / "configured"
            configured.mkdir()
            try:
                extension, overrides = read_workshop_extension(archive, members(archive), index, prefix, member, configured)
                if extension:
                    result, title = lpk_preview(embedded, configured, config, overrides)
                    for replacement in overrides.values():
                        replacement.unlink()
                    (configured / "lovepet-extension.json").write_text(json.dumps(extension, ensure_ascii=False), "utf-8")
            except (ValueError, KeyError, TypeError, AttributeError, BadZipFile, RuntimeError, EOFError):
                # Invalid optional files must not affect importing the original workshop model.
                extension = {}
            if extension:
                configured.rename(destination)
                return destination / result.name, extension.get("name", title)

        native = working / "native"
        result, title = lpk_preview(embedded, native, config)
        native.rename(destination)
        return destination / result.name, title


def member_mask(seed):
    # Same repeating STD2_0/STM_1_0 member encoding as tools/process_lpk.py.
    key = 0
    for character in seed:
        key = (key * 31 + ord(character)) & 0xFFFFFFFF
    stream = bytearray()
    for _ in range(1024):
        key = ((2531011 + 214013 * key) >> 16) & 0xFFFF
        stream.append(key & 255)
    return bytes(stream)


def decode_chunk(data, mask):
    if not mask:
        return data
    repeated = (mask * ((len(data) + 1023) // 1024))[:len(data)]
    return (int.from_bytes(data, "little") ^ int.from_bytes(repeated, "little")).to_bytes(len(data), "little")


def packed_resources(source, metadata, workshop):
    kind = metadata.get("type")
    if kind not in {"STD2_0", "STM_1_0"}:
        raise ValueError(f"暂不支持此 LPK 类型：{kind or '未知'}")
    # EX Studio also writes an empty flag for packages encoded with the standard member mask.
    if str(metadata.get("encrypt", "true")).lower() == "false":
        return lambda _: b""
    identity = str(metadata.get("id", ""))
    if not identity or len(identity) > 128:
        raise ValueError("LPK 缺少有效的模型编号")
    if kind != "STM_1_0":
        return lambda name: member_mask(identity + name)
    if workshop is None:
        sidecar = source.parent / "config.json"
        if not sidecar.is_file() or sidecar.stat().st_size > JSON_LIMIT:
            raise ValueError("创意工坊 LPK 缺少同目录的 config.json，请直接导入完整 WPK")
        workshop = json_data(folder_file(source.parent.resolve(), "config.json").read_bytes())
    item = str(workshop.get("fileId") or "")
    if not item:
        item = PurePosixPath(reference(workshop.get("lpkFile"))).stem
    tag = workshop.get("metaData")
    if not item.isdecimal() or len(item) > 24 or not isinstance(tag, str) or not tag or len(tag) > 256:
        raise ValueError("创意工坊模型配置缺少有效的物品编号或元数据")
    return lambda name: member_mask(identity + item + name + tag)


def entry_names(metadata, files):
    declared = []
    for role in metadata.get("list", []):
        for costume in role.get("costume", []):
            if costume.get("path"):
                declared.append(reference(costume["path"]))
    if not declared:
        declared = [name for name in files if name.lower().endswith((".model3.json", ".model.json"))]
    return dict.fromkeys(declared)


def model_parts(model):
    if model.get("type") == 9:
        return False, model, "skeleton", "atlases"
    modern = "FileReferences" in model
    refs = model.get("FileReferences") if modern else model
    if not isinstance(refs, dict):
        return None
    moc = "Moc" if modern else "model"
    textures = "Textures" if modern else "textures"
    if not isinstance(refs.get(moc), str) or not isinstance(refs.get(textures), list) or not refs[textures]:
        return None
    return modern, refs, moc, textures


def commands(refs, modern, group):
    groups = refs.get("Motions" if modern else "motions")
    if not isinstance(groups, dict) or not isinstance(groups.get(group), list):
        return
    for event in groups[group]:
        if not isinstance(event, dict):
            continue
        for key in (("Command", "PostCommand") if modern else ("command", "post_command")):
            text = event.get(key)
            if isinstance(text, str):
                yield text


def carrier_initial(root, graph):
    record = graph[root]
    if "l2d_carrier_" not in record["id"]:
        return root
    groups = {name.casefold(): events for name, events in record["groups"].items()}
    switches = sorted(name for name in groups if name.startswith("carrier_switch_"))
    visited = set()
    # Follow the default boot chain before considering alternate outfit switches.
    for pending in (["start"], switches):
        for target in pending:
            if len(visited) >= 32:
                return root
            if target in visited:
                continue
            visited.add(target)
            group, _, event = target.partition(":")
            rows = groups.get(group.strip())
            if not isinstance(rows, list):
                continue
            for row in rows[:512]:
                if not isinstance(row, dict):
                    continue
                if event and str(row.get("Name", row.get("name", ""))).casefold() != event.strip():
                    continue
                for key in ("Command", "command", "PostCommand", "post_command"):
                    command = row.get(key)
                    if not isinstance(command, str):
                        continue
                    for match in START_SUBMODEL.finditer(command):
                        child = record["links"].get(match[1].replace(r"\ ", " "))
                        candidate = graph.get(child)
                        if candidate and not candidate["id"].endswith(("_menu", "_hits")) and textures_key(candidate):
                            return child
                next_group = row.get("NextMtn", row.get("next_mtn"))
                if isinstance(next_group, str):
                    next_target = next_group.strip().casefold()
                    if next_target and next_target not in visited and next_target not in pending:
                        pending.append(next_target)
    return root


def json_preview(source, destination):
    root = source.parent.resolve()

    def file(name):
        return folder_file(root, reference(name))

    def load(name):
        model = file(name)
        if model.stat().st_size > JSON_LIMIT:
            raise ValueError("模型 JSON 文件过大")
        return json_data(model.read_bytes())

    def exists(name):
        try:
            file(name)
        except ValueError:
            return False
        return True

    def open_resource(name):
        asset = file(name)
        return asset.stat().st_size, asset.open("rb"), b""

    model = load(source.name)
    parts = model_parts(model)
    if parts is None:
        raise ValueError("请选择包含模型和贴图引用的 Live2D 或 Spine JSON")
    return render_graph(destination, (source.name, model, parts), load, exists, open_resource, relative_paths=True)


def lpk_preview(source, destination, workshop=None, overrides=None):
    overrides = overrides or {}
    if source.stat().st_size > MAX_BYTES:
        raise ValueError("模型包超过 2 GB")
    with ZipFile(source) as archive:
        files = members(archive, native_only=True)
        config = files.get(META) or files.get("config.mlve")
        if config is None:
            raise ValueError("LPK 缺少模型配置")
        metadata = archive_json(archive, config)
        mask_for = packed_resources(source, metadata, workshop)
        if set(overrides) - files.keys():
            raise ValueError("替换素材找不到原始文件")

        def load(name):
            if name in overrides:
                if overrides[name].stat().st_size > JSON_LIMIT:
                    raise ValueError("替换模型配置过大")
                return json_data(overrides[name].read_bytes())
            member = files.get(name)
            if member is None or member.file_size > JSON_LIMIT:
                raise ValueError(f"LPK 缺少有效的模型配置：{name}")
            return json_data(decode_chunk(archive.read(member), mask_for(name)))

        # Some workshop exports use the zero seed for a package flagged as unencrypted.
        names = entry_names(metadata, files)
        if metadata.get("type") == "STM_1_0" and names and not mask_for(next(iter(names))):
            first = files.get(next(iter(names)))
            if first is not None:
                with archive.open(first) as file:
                    raw = file.read(1024).lstrip(b"\xef\xbb\xbf \r\n\t")
                if not raw.startswith(b"{"):
                    mask_for = lambda _: member_mask("")

        picked = None
        for entry in names:
            model = load(entry)
            parts = model_parts(model)
            if parts is not None:
                picked = (entry, model, parts)
                break
        if picked is None:
            raise ValueError("模型包里没有可预览的 Live2D 或 Spine 模型")

        def open_resource(name):
            member = files.get(name)
            if member is None:
                raise ValueError(f"模型包缺少资源：{name}")
            replacement = overrides.get(name)
            if replacement:
                return replacement.stat().st_size, replacement.open("rb"), b""
            return member.file_size, archive.open(member), mask_for(name)

        result = render_graph(destination, picked, load, files.__contains__, open_resource)
        title = (workshop or {}).get("title") or metadata.get("name")
        return result, title if isinstance(title, str) else None


def render_graph(destination, picked, load, exists, open_resource, *, relative_paths=False):
    destination.mkdir(parents=True, exist_ok=True)
    total = 0
    exported = {}

    def asset(name, kind):
        nonlocal total
        name = reference(name)
        key = (name, kind)
        if key in exported:
            return exported[key]
        size, incoming, stream_mask = open_resource(name)
        with incoming:
            if total + size > MAX_BYTES:
                raise ValueError("模型包的渲染资源超过 2 GB")
            first = decode_chunk(incoming.read(CHUNK), stream_mask)
            suffix = asset_suffix(first, kind)
            file = destination / (f"resource-{len(exported)}" + suffix)
            with file.open("xb") as output:
                output.write(first)
                while chunk := incoming.read(CHUNK):
                    output.write(decode_chunk(chunk, stream_mask))
        total += size
        exported[key] = file.name
        return file.name

    def related(model, value):
        name = reference(value.replace(r"\ ", " ") if isinstance(value, str) else value)
        if relative_paths and "/" in model:
            nested = model.rsplit("/", 1)[0] + "/" + name
            if exists(nested):
                return nested
        return name

    root, source_model, parts = picked
    graph = {}
    pending = {root: (source_model, parts)}
    while pending and len(graph) < 32:
        name = next(iter(pending))
        raw, parts = pending.pop(name)
        modern, refs, moc, textures = parts
        spine = moc == "skeleton"
        options = raw.get("Options" if modern else "options")
        id_key = "Id" if modern else "id"
        options = typed(options, dict)
        identity = str(options.get(id_key, raw.get(id_key, "")))
        controllers = typed(raw.get("Controllers" if modern else "controllers"), dict)
        drag = controllers.get("ParamHit" if modern else "param_hit")
        if spine:
            model = {"type": 9, "skeleton": asset(related(name, refs.get("skeleton")), "skeleton"),
                     "atlases": spine_atlases(refs.get("atlases"), lambda value, kind: asset(related(name, value), kind))}
        else:
            texture_files = [related(name, value) for value in refs[textures]]
            for text in commands(refs, modern, "Start" if modern else "start"):
                for replacement in START_TEXTURE.finditer(text):
                    index = int(replacement[1])
                    file = related(name, replacement[2])
                    if index < len(texture_files) and exists(file):
                        texture_files[index] = file
            model = {moc: asset(related(name, refs[moc]), "moc3" if modern else "moc")}
            if not identity.endswith("_hits"):
                model[textures] = [asset(value, "texture") for value in texture_files]
                for key in (("Physics", "Pose") if modern else ("physics", "pose")):
                    if refs.get(key):
                        model[key] = asset(related(name, refs[key]), "json")
        native_names = ("AutoBreath", "ExtraMotion", "AnisoLevel") if modern else ("auto_breath", "extra_motion", "aniso_level")
        native_options = {key: raw[key] for key in native_names if key in raw}
        native_options["Groups"] = typed(raw.get("Groups" if modern else "groups"), list)
        graph[name] = {
            "id": identity, "modern": modern, "model": model,
            "areas": typed(raw.get("HitAreas" if modern else "hit_areas"), list),
            "groups": typed(refs.get("Motions" if modern else "motions", raw.get("Motions" if modern else "motions")), dict),
            "expressions": typed(refs.get("Expressions" if modern else "expressions", raw.get("Expressions" if modern else "expressions")), list),
            "controllers": controllers, "options": options,
            "nativeOptions": native_options,
            "dragParams": drag if isinstance(drag, list) else typed(
                drag.get("Items" if modern else "items", []) if isinstance(drag, dict)
                else raw.get("HitParams" if modern else "hit_params"), list),
            "dragEnabled": drag.get("Enabled" if modern else "enabled", True) if isinstance(drag, dict) else True,
            "resources": {}, "links": {},
        }
        record = graph[name]

        def model_asset(value, kind):
            return asset(related(name, value), kind)

        # Native response scripts stay inert. Only references used by the declarative player are exported.
        for rows in record["groups"].values():
            if not isinstance(rows, list):
                continue
            for event in rows[:512]:
                if not isinstance(event, dict):
                    continue
                if not spine:
                    export_optional(event.get("File" if modern else "file"), "motion3" if modern else "motion", record, model_asset)
                export_optional(event.get("Sound" if modern else "sound"), "sound", record, model_asset)
                for command in (event.get("Command" if modern else "command"), event.get("PostCommand" if modern else "post_command")):
                    if not isinstance(command, str):
                        continue
                    for match in SET_EXPRESSION.finditer(command):
                        export_optional(match[1].replace(r"\ ", " "), "expression", record, model_asset)
                    for match in START_TEXTURE.finditer(command):
                        export_optional(match[2].replace(r"\ ", " "), "texture", record, model_asset)
                    for match in MODEL_LINK.finditer(command):
                        try:
                            child = related(name, match[1])
                        except ValueError:
                            continue
                        if not exists(child):
                            continue
                        record["links"][match[1].replace(r"\ ", " ")] = child
                        if child not in graph and child not in pending and len(pending) < 32:
                            child_model = load(child)
                            child_parts = model_parts(child_model)
                            if child_parts:
                                pending[child] = (child_model, child_parts)
        for expression in record["expressions"]:
            if isinstance(expression, dict):
                export_optional(expression.get("File" if modern else "file"), "expression", record, model_asset)
    visible = carrier_initial(root, graph)
    model = graph[visible]["model"]
    modern = graph[visible]["modern"]
    entry = destination / ("model.model3.json" if modern else "model.model.json")
    preview = {"Version": 3, "FileReferences": model} if modern else model
    entry.write_text(json.dumps(preview), "utf-8")
    menu_models = [key for key, record in graph.items() if record["id"].endswith("_menu")]
    (destination / "viewer.json").write_text(json.dumps(
        {"root": root, "initial": visible, "models": graph, "menuModels": menu_models}), "utf-8")
    return entry


def textures_key(record):
    return record and record["model"].get("atlases" if record["model"].get("type") == 9 else "Textures" if record["modern"] else "textures")


def spine_atlases(value, asset):
    if not isinstance(value, list) or not 0 < len(value) <= 64:
        raise ValueError("Spine 图集配置无效")
    result = []
    for entry in value:
        if not isinstance(entry, dict):
            raise ValueError("Spine 图集配置无效")
        names, textures = entry.get("tex_names"), entry.get("textures")
        if (not isinstance(names, list) or not isinstance(textures, list) or not 0 < len(names) == len(textures) <= 64
                or any(not isinstance(name, str) or not name for name in names)):
            raise ValueError("Spine 图集页和贴图必须一一对应")
        result.append({"atlas": asset(entry.get("atlas"), "atlas"), "tex_names": names,
                       "textures": [asset(file, "texture") for file in textures]})
    return result


def typed(value, expected):
    return value if isinstance(value, expected) else expected()


def export_optional(reference, kind, record, asset):
    if not isinstance(reference, str) or not reference or reference in record["resources"]:
        return
    try:
        record["resources"][reference] = asset(reference, kind)
    except ValueError:
        pass


def asset_suffix(data, kind):
    if kind == "skeleton" and data:
        return ".json" if data.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"{") else ".skel"
    if kind == "atlas" and data.strip() and b"\0" not in data:
        return ".atlas"
    if kind == "moc3" and data.startswith(b"MOC3"):
        return ".moc3"
    if kind == "moc" and data.startswith(b"moc"):
        return ".moc"
    if kind == "json" and data.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"{"):
        return ".json"
    if kind in {"motion3", "expression"} and data.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"{"):
        return ".motion3.json" if kind == "motion3" else ".exp3.json"
    if kind == "motion" and data.strip() and b"\0" not in data:
        return ".mtn"
    if kind == "sound":
        if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
            return ".wav"
        if data.startswith(b"OggS"):
            return ".ogg"
        if data.startswith(b"ID3") or len(data) > 1 and data[0] == 255 and data[1] & 224 == 224:
            return ".mp3"
    if kind == "texture":
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return ".png"
        if data.startswith(b"\xff\xd8\xff"):
            return ".jpg"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return ".webp"
    raise ValueError("模型资源格式不支持，或与模型包配置不匹配")
