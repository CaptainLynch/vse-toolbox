"""Read-only settings and table contracts for the offline signing CLI."""

from __future__ import annotations

import codecs
import csv
import hashlib
import io
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from .contract import Failure, _timestamp, invalid
from .paths import REPO, check_local, check_path, hold_directories, installation_root, is_bundled, read_file, relative_parts
from .sign_modules import leaf

MAX_BYTES = 2 * 1024**2
MAX_ROWS = 10_000
MODES = ("overlay", "replace")
TABLE_KEYS = {"roster": "name", "rules": "id"}
TABLE_FIELDS = {"roster": ("name", "department"), "rules": ("id", "name", "remark", "aliases", "enabled")}
TABLE_FORMATS = {
    "utf8-csv": ("utf-8-sig", "utf-8-sig", ",", b""),
    "gbk-csv": ("gbk", "gbk", ",", b""),
    "utf16-tsv": ("utf-16", "utf-16-le", "\t", codecs.BOM_UTF16_LE),
}
SETTINGS_FIELDS = {"version", "revision", "roster", "rules", "vocabulary", "personAreas", "areaNames"}
EDITABLE = ("roster", "rules", "vocabulary", "personAreas", "areaNames")
RULE_ID = re.compile(r"[A-Za-z0-9_-]{1,20}")
SHA256 = re.compile(r"[0-9a-f]{64}")
_CSV_LOCK = Lock()


class ConfigConflict(Failure):
    def __init__(self, code="config_invalid"):
        super().__init__("invalid_request", code)


def _canonical_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def canonical_sha256(value):
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _budget(condition):
    if not condition:
        raise Failure("blocked", "config_budget_exceeded")


def _require(condition):
    if not condition:
        raise invalid("config_invalid")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


def _reject_constant(_value):
    raise invalid("config_invalid")


def decode_json(raw):
    _budget(len(raw) <= MAX_BYTES)
    try:
        return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise invalid("config_invalid") from None


def _read(path, missing):
    try:
        return read_file(path, MAX_BYTES)
    except FileNotFoundError:
        if missing is None:
            return None
        raise invalid(missing) from None
    except OSError:
        raise invalid("unsafe_path") from None
    except Failure as exc:
        if exc.code == "input_budget_exceeded":
            raise Failure("blocked", "config_budget_exceeded") from None
        raise


def _protected_roots():
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).parent
        return (installation_root(exe_dir) or exe_dir, Path(sys._MEIPASS))
    if not is_bundled():
        return (REPO / "skills", REPO / "tools" / "aipro", REPO / "plugins" / "sign_daily")
    package = REPO.parents[1] if REPO.parent.name == "scripts" else REPO.parent
    deployment = package.parent.parent
    if package.parent.name in ("skills", "workpackages") and (
        (deployment / "SHA256SUMS.txt").is_file()
        or ((deployment / "skills").is_dir() and (deployment / "workpackages").is_dir())
    ):
        return (deployment,)
    return (package,)


def _overlap(left, right):
    return left.is_relative_to(right) or right.is_relative_to(left)


def protect_write_path(config_dir, output):
    """Protect adapter output paths even when the settings document is invalid."""
    if not isinstance(config_dir, str) or output is None:
        return
    config = Path(os.path.abspath(config_dir))
    destination = check_local(Path(os.path.abspath(output)))
    try:
        if _overlap(config, destination):
            raise invalid("unsafe_path")
        check_path(destination.parent, directory=True)
    except (OSError, ValueError):
        raise invalid("unsafe_path") from None


def config_directory(value, *, out_dir=None):
    if not isinstance(value, str) or not value:
        raise invalid("unsafe_path")
    path = check_local(Path(value))
    if os.name != "nt" and any(len(relative_parts(part)) != 1 for part in path.parts[1:]):
        raise invalid("unsafe_path")
    protected = _protected_roots()
    if out_dir is not None:
        protected = (*protected, check_local(Path(out_dir)))
    if any(_overlap(path, root) for root in protected):
        raise invalid("unsafe_path")
    return path


def _text(value, *, nonempty=False, strip=False):
    _require(isinstance(value, str) and (not nonempty or value.strip()))
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise invalid("config_invalid") from None
    return value.strip() if strip else value


def _name(value):
    name, _ = leaf("rules").normalize_name(_text(value, nonempty=True))
    return _text(name, nonempty=True)


def _revision(value):
    _require(type(value) is int and value >= 0)
    return value


def _vocabulary(value):
    settings, rules = leaf("settings"), leaf("rules")
    if value is None:
        return None, rules.Vocabulary()
    _require(isinstance(value, dict) and set(value) == {"globalExcludes", "synonyms", "orientation", "suffixes"})
    try:
        clean = settings.validate_vocabulary(value)
        _canonical_bytes(clean)
    except (ValueError, TypeError):
        raise invalid("config_invalid") from None
    _require(len(clean["synonyms"]) == len(value["synonyms"]))
    canonicals = set()
    targets = {}
    for canonical, aliases in clean["synonyms"].items():
        key = rules.l1_normalize(canonical)
        _require(key and key not in canonicals)
        canonicals.add(key)
        for term in (key, *(rules.l1_normalize(alias) for alias in aliases)):
            _require(term and targets.setdefault(term, key) == key)
    return clean, settings.to_vocabulary(clean)


def _mapping(value, *, areas=False):
    _require(isinstance(value, dict))
    _budget(len(value) <= MAX_ROWS)
    rules = leaf("rules")
    allowed = set(rules.COUNTERSIGN_COLUMNS) - set(rules.INTERNAL_COLUMNS)
    out = {}
    for key, label in value.items():
        if areas:
            _require(isinstance(key, str) and key in allowed)
        else:
            key = _name(key)
        if key in out:
            raise ConfigConflict()
        out[key] = _text(label, nonempty=True, strip=True)
    return dict(sorted(out.items()))


def _build_rule(row, vocab):
    aliases = (alias for alias in re.split(r"[、,，;；]+", row["aliases"]) if alias.strip())
    return leaf("rules").build_rule(row["id"], row["name"], row["remark"], vocab, aliases)


def _sort_rows(rows, dataset):
    if dataset == "rules":
        key = leaf("settings")._rule_sort_key
        return sorted(rows, key=lambda row: (key(row["id"]), row["id"]))
    return sorted(rows, key=lambda row: row["name"])


def _validate_row(raw, dataset, vocab):
    fields = TABLE_FIELDS[dataset]
    primary = TABLE_KEYS[dataset]
    _require(isinstance(raw, dict) and {primary, "deleted"} <= raw.keys() <= {*fields, "deleted"})
    deleted = raw["deleted"]
    _require(type(deleted) is bool and (deleted or set(raw) == {*fields, "deleted"}))
    if dataset == "roster":
        return {
            "name": _name(raw["name"]), "department": _text(raw.get("department", ""), nonempty=not deleted, strip=True),
            "deleted": deleted,
        }
    rule_id = _text(raw["id"])
    _require(RULE_ID.fullmatch(rule_id) is not None)
    enabled = raw.get("enabled", True)
    _require(type(enabled) is bool)
    row = {
        "id": rule_id, "name": _text(raw.get("name", ""), nonempty=not deleted, strip=True),
        "remark": _text(raw.get("remark", "")), "aliases": _text(raw.get("aliases", "")),
        "enabled": enabled, "deleted": deleted,
    }
    _require(deleted or bool(_build_rule(row, vocab).core_groups))
    return row


def _validate_rows(rows, dataset, vocab):
    _require(isinstance(rows, list))
    _budget(len(rows) <= MAX_ROWS)
    primary = TABLE_KEYS[dataset]
    clean = [_validate_row(row, dataset, vocab) for row in rows]
    if len({row[primary] for row in clean}) != len(clean):
        raise ConfigConflict()
    return _sort_rows(clean, dataset)


def _dataset(value, dataset, vocab):
    _require(isinstance(value, dict) and set(value) == {"mode", "rows"} and value["mode"] in MODES)
    return {"mode": value["mode"], "rows": _validate_rows(value["rows"], dataset, vocab)}


def validate_settings(value):
    _require(isinstance(value, dict) and set(value) == SETTINGS_FIELDS)
    _require(type(value["version"]) is int and value["version"] == 1)
    revision = _revision(value["revision"])
    vocabulary, vocab = _vocabulary(value["vocabulary"])
    clean = {
        "version": 1, "revision": revision,
        **{dataset: _dataset(value[dataset], dataset, vocab) for dataset in TABLE_KEYS},
        "vocabulary": vocabulary,
        "personAreas": _mapping(value["personAreas"]), "areaNames": _mapping(value["areaNames"], areas=True),
    }
    _budget(len(_canonical_bytes(clean)) <= MAX_BYTES)
    return clean


def initial_settings():
    return {
        "version": 1, "revision": 0,
        **{dataset: {"mode": "overlay", "rows": []} for dataset in TABLE_KEYS},
        "vocabulary": None, "personAreas": {}, "areaNames": {},
    }


def _seed_rows(dataset):
    service = leaf("service")
    if dataset == "roster":
        return [{"name": name, "department": dept, "deleted": False} for name, dept in service.seed_roster()]
    return [{**row, "deleted": False} for row in service.seed_rule_rows()]


def _effective_rows(doc, dataset):
    section = doc[dataset] if doc is not None else {"mode": "overlay", "rows": []}
    primary = TABLE_KEYS[dataset]
    rows = {row[primary]: row for row in _seed_rows(dataset)} if section["mode"] == "overlay" else {}
    for row in section["rows"]:
        key = row[primary]
        if row["deleted"]:
            rows.pop(key, None)
        else:
            rows[key] = row
    return _sort_rows(rows.values(), dataset)


def rules_digest(effective):
    vocab = effective.vocab
    payload = {
        "rules": [
            {"ruleId": rule.rule_id, "coreGroups": rule.core_groups, "excludes": rule.excludes}
            for rule in effective.rules
        ],
        "vocab": {
            "orientation": vocab.orientation, "suffixes": vocab.suffixes,
            "globalExcludes": vocab.global_excludes, "synonyms": vocab.synonyms,
        },
    }
    return canonical_sha256(payload)


@dataclass(frozen=True)
class LoadedConfig:
    effective: object
    config_meta: dict
    directory: Path | None = None
    content_digest: str | None = None


def valid_config_meta(data):
    if not isinstance(data, dict) or not {"seedVersion", "configVersion", "configRevision"} <= data.keys():
        return False
    if data["seedVersion"] is not None and not isinstance(data["seedVersion"], str):
        return False
    if any(not isinstance(data.get(key), str) or not SHA256.fullmatch(data[key])
           for key in ("rulesDigest", "rosterDigest")):
        return False
    version, revision = data["configVersion"], data["configRevision"]
    modes = (data.get("rosterMode"), data.get("rulesMode"))
    if data.get("settingsSource") == "release_seed":
        return version is None and revision is None and modes == ("seed", "seed")
    return (
        data.get("settingsSource") == "external_config" and type(version) is int and version == 1
        and type(revision) is int and revision >= 0 and all(mode in MODES for mode in modes)
    )


def _read_settings(path):
    return validate_settings(decode_json(_read(path / "settings.json", "config_unavailable")))


def _checked_directory(path):
    try:
        with hold_directories(path):
            return _read_settings(path)
    except FileNotFoundError:
        raise invalid("config_unavailable") from None
    except OSError:
        raise invalid("unsafe_path") from None


def load_config(value=None, *, out_dir=None):
    service, rules = leaf("service"), leaf("rules")
    directory = config_directory(value, out_dir=out_dir) if value is not None else None
    doc = _checked_directory(directory) if directory is not None else None
    _, vocab = _vocabulary(doc["vocabulary"] if doc is not None else None)
    roster = [(row["name"], row["department"]) for row in _effective_rows(doc, "roster")]
    effective = service.Effective(
        rules.Roster(roster), [_build_rule(row, vocab) for row in _effective_rows(doc, "rules") if row["enabled"]],
        vocab, doc["personAreas"] if doc is not None else {}, doc["areaNames"] if doc is not None else {},
    )
    meta = {
        "settingsSource": "release_seed" if doc is None else "external_config",
        "configVersion": None if doc is None else doc["version"],
        "configRevision": None if doc is None else doc["revision"],
        "rosterMode": "seed" if doc is None else doc["roster"]["mode"],
        "rulesMode": "seed" if doc is None else doc["rules"]["mode"],
        "seedVersion": service.seed_version(),
        "rosterDigest": canonical_sha256({
            "entries": roster, "personAreas": effective.person_areas, "areaNames": effective.area_names,
        }),
        "rulesDigest": rules_digest(effective),
    }
    content_digest = canonical_sha256({key: doc[key] for key in (*EDITABLE, "version")}) if doc is not None else None
    return LoadedConfig(effective, meta, directory, content_digest)


def load_decisions(directory, project_binding):
    """Read the exact project's ledger and return its validated decisions by key."""
    raw = _read(directory / "decisions" / f"{canonical_sha256(project_binding)}.json", None)
    if raw is None:
        return {}
    doc = decode_json(raw)
    legacy = {"version", "revision", "projectBinding", "decisions"}
    current = {"version", "revision", "projectBinding", "updatedAt", "items"}
    _require(isinstance(doc, dict) and set(doc) in (legacy, current))
    _require(type(doc["version"]) is int and doc["version"] == 1 and doc["projectBinding"] == project_binding)
    _revision(doc["revision"])
    if "items" in doc:
        _decision_timestamp(doc["updatedAt"])
    decisions = doc.get("items", doc.get("decisions"))
    _require(isinstance(decisions, list))
    _budget(len(decisions) <= MAX_ROWS)
    items = {}
    for entry in decisions:
        required = {"key", "include", "rulesDigest", "confirmedAt"}
        _require(isinstance(entry, dict) and required <= entry.keys() <= required | {"autoResult", "ruleId"})
        key = _text(entry["key"], nonempty=True)
        _require(key == leaf("rules").conclusion_key(key) and key not in items and type(entry["include"]) is bool)
        _require(SHA256.fullmatch(_text(entry["rulesDigest"])) is not None)
        _decision_timestamp(entry["confirmedAt"])
        _require(entry.get("autoResult") in (None, "hit", "suspect"))
        if entry.get("ruleId") is not None:
            _require(RULE_ID.fullmatch(_text(entry["ruleId"])) is not None)
        items[key] = entry
    return items


def _decision_timestamp(value):
    try:
        _timestamp(_text(value, nonempty=True))
    except Failure:
        raise invalid("config_invalid") from None


def _table_spec(dataset, view, fmt):
    if not isinstance(fmt, str) or dataset not in TABLE_KEYS or view not in ("effective", "local") or fmt not in TABLE_FORMATS:
        raise invalid("invalid_table")
    settings = leaf("settings")
    header = settings.ROSTER_HEADERS if dataset == "roster" else settings.RULE_HEADERS
    fields = TABLE_FIELDS[dataset]
    if view == "local":
        header = (*header, "删除")
        fields = (*fields, "deleted")
    return header, fields, TABLE_FORMATS[fmt]


def export_table(doc, dataset, view, fmt):
    header, fields, (_, encoding, delimiter, bom) = _table_spec(dataset, view, fmt)
    rows = doc[dataset]["rows"] if view == "local" else _effective_rows(doc, dataset)
    _budget(len(rows) <= MAX_ROWS)
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter=delimiter, lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        rendered = {**row, "deleted": "是" if row["deleted"] else "否"}
        if dataset == "rules":
            rendered["enabled"] = "启用" if row["enabled"] else "停用"
        writer.writerow([rendered[field] for field in fields])
    try:
        raw = bom + stream.getvalue().encode(encoding)
    except UnicodeError:
        raise invalid("invalid_table") from None
    _budget(len(raw) <= MAX_BYTES)
    return raw


def _table_rows(raw, header, fields, encoding, delimiter, dataset, view):
    _budget(len(raw) <= MAX_BYTES)
    if encoding == "utf-16" and not raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        raise invalid("invalid_table")
    settings = leaf("settings")
    reader = csv.reader(io.StringIO(raw.decode(encoding), newline=""), delimiter=delimiter, strict=True)
    incoming = next(reader, [])
    if len(set(incoming)) != len(incoming) or not set(incoming) <= set(header):
        raise invalid("invalid_table")
    columns = dict(zip(header, fields))
    required = {"姓名", "科室"} if dataset == "roster" else {"零件名称", "备注"}
    if view == "local":
        required.add("删除")
    if not required <= set(incoming):
        raise invalid("invalid_table")
    rows = []
    for cells in reader:
        if not cells:
            continue
        _budget(len(rows) < MAX_ROWS)
        if len(cells) != len(incoming):
            raise invalid("invalid_table")
        row = dict(zip((columns[col] for col in incoming), cells))
        deleted = row.get("deleted", "否").strip()
        if deleted not in ("是", "否"):
            raise invalid("invalid_table")
        row["deleted"] = deleted == "是"
        if dataset == "rules":
            flag = row.get("enabled", "").strip().lower()
            if flag not in settings._TRUE | settings._FALSE:
                raise invalid("invalid_table")
            row.update(id=row.get("id", "").strip(), aliases=row.get("aliases", ""), enabled=flag not in settings._FALSE)
            if row["deleted"] and not row["id"]:
                raise invalid("invalid_table")
        rows.append(row)
    return rows


def _assign_rule_ids(rows, doc):
    occupied = {row["id"] for row in (*_seed_rows("rules"), *doc["rules"]["rows"], *rows)}
    number = 1
    for row in rows:
        if row["id"]:
            continue
        while f"LC{number:02}" in occupied:
            number += 1
        row["id"] = f"LC{number:02}"
        occupied.add(row["id"])


def parse_table(raw, dataset, view, fmt, doc):
    header, fields, (encoding, _, delimiter, _) = _table_spec(dataset, view, fmt)
    try:
        # csv's process-wide default limits fields to 128 KiB. The bounded
        # input size is the field ceiling for this reader as well.
        with _CSV_LOCK:
            previous_limit = csv.field_size_limit(MAX_BYTES)
            try:
                rows = _table_rows(raw, header, fields, encoding, delimiter, dataset, view)
            finally:
                csv.field_size_limit(previous_limit)
        if dataset == "rules":
            _assign_rule_ids(rows, doc)
        _, vocab = _vocabulary(doc["vocabulary"])
        return _validate_rows(rows, dataset, vocab)
    except (UnicodeError, csv.Error):
        raise invalid("invalid_table") from None
    except ConfigConflict:
        raise ConfigConflict("invalid_table") from None
    except Failure as exc:
        if exc.code == "config_invalid":
            raise invalid("invalid_table") from None
        raise


def _diff_dataset(before, after, dataset):
    primary = TABLE_KEYS.get(dataset)
    if primary is not None:
        old = {row[primary]: row for row in before["rows"]}
        new = {row[primary]: row for row in after["rows"]}
    else:
        old, new = before or {}, after or {}
    return {
        "added": len(new.keys() - old.keys()), "removed": len(old.keys() - new.keys()),
        "changed": sum(old[key] != new[key] for key in old.keys() & new.keys()),
        **({"modeBefore": before["mode"], "modeAfter": after["mode"]} if primary is not None else {}),
    }


def _preview(current, proposed, operation, dataset, input_digest):
    diff = {key: _diff_dataset(current[key], proposed[key], key) for key in EDITABLE}
    for key in TABLE_KEYS:
        if proposed[key] != current[key]:
            before = {**current[key], "rows": _effective_rows(current, key)}
            after = {**proposed[key], "rows": _effective_rows(proposed, key)}
            diff[key]["effective"] = _diff_dataset(before, after, key)
    change = {key: proposed[key] for key in EDITABLE if proposed[key] != current[key]}
    mode = proposed[dataset]["mode"] if dataset in TABLE_KEYS else None
    return {
        "previewDigest": canonical_sha256({
            "operation": operation, "revision": current["revision"], "dataset": dataset, "mode": mode,
            "currentDigest": canonical_sha256(current), "changes": change, "inputSha256": input_digest,
        }),
        "nextSettings": proposed, "diffSummary": diff, "conflicts": [], "errors": [],
    }


def _preview_edit(current, request, dataset):
    changes = request["changes"]
    if dataset not in TABLE_KEYS:
        return {**current, dataset: changes}
    mode = request["mode"]
    _, vocab = _vocabulary(current["vocabulary"])
    rows = _validate_rows(changes, dataset, vocab)
    primary = TABLE_KEYS[dataset]
    merged = {row[primary]: row for row in current[dataset]["rows"]}
    if "removeKeys" in request:
        keys = request["removeKeys"]
        _require(isinstance(keys, list))
        _budget(len(keys) <= MAX_ROWS)
        remove = [_name(key) if dataset == "roster" else _text(key, nonempty=True) for key in keys]
        _require(len(remove) == len(set(remove)) and set(remove) <= merged.keys())
        _require(not set(remove).intersection(row[primary] for row in rows))
        for key in remove:
            del merged[key]
    merged.update((row[primary], row) for row in rows)
    return {**current, dataset: {"mode": mode, "rows": list(merged.values())}}


def config_operation(request):
    """Compute an operation for the local writer's JSON stdin protocol.

    Every request has op and configDir. Edit upserts changes by primary key
    (tables require mode), or replaces one of the mapping/vocabulary values.
    Import replaces the selected local table from tablePath, view and format
    with the requested mode. Restore reads exactly backupRevision for one
    dataset or all settings. Export returns raw bytes for its view and format.
    """
    if (not isinstance(request, dict) or not isinstance(request.get("op"), str)
            or not isinstance(request.get("dataset", ""), str)):
        raise invalid()
    op = request["op"]
    dataset = request.get("dataset")
    common = {"op", "configDir"}
    if op == "init-doc" and set(request) == common:
        path = config_directory(request["configDir"])
        try:
            check_path(path, directory=True)
            check_path(path / "settings.json")
        except FileNotFoundError:
            current = initial_settings()
            return _preview(current, current, op, "settings", canonical_sha256(None))
        except OSError:
            raise invalid("unsafe_path") from None
        raise invalid("output_exists")
    if op == "preview-edit" and dataset in EDITABLE:
        expected = {"dataset", "changes"} | ({"mode"} if dataset in TABLE_KEYS else set())
        if dataset in TABLE_KEYS and "removeKeys" in request:
            expected.add("removeKeys")
    elif op == "preview-import" and dataset in TABLE_KEYS:
        expected = {"dataset", "mode", "view", "format", "tablePath"}
    elif op == "preview-restore" and dataset in (*EDITABLE, "settings"):
        expected = {"dataset", "backupRevision"}
    elif op == "export-table" and dataset in TABLE_KEYS:
        expected = {"dataset", "view", "format"}
    else:
        raise invalid()
    if set(request) != common | expected:
        raise invalid()
    path = config_directory(request["configDir"])
    current = _checked_directory(path)
    if op == "export-table":
        return export_table(current, dataset, request["view"], request["format"])
    if op == "preview-restore":
        revision = _revision(request["backupRevision"])
        raw = _read(path / "backups" / "settings" / f"{revision}.json", "config_unavailable")
        backup = validate_settings(decode_json(raw))
        _require(backup["revision"] == revision)
        proposed = backup if dataset == "settings" else {**current, dataset: backup[dataset]}
    elif op == "preview-import":
        table_path = check_local(Path(_text(request["tablePath"], nonempty=True)))
        raw = _read(table_path, "invalid_table")
        rows = parse_table(raw, dataset, request["view"], request["format"], current)
        proposed = {**current, dataset: {"mode": request["mode"], "rows": rows}}
    else:
        raw = _canonical_bytes({key: request[key] for key in expected})
        proposed = _preview_edit(current, request, dataset)
    proposed = validate_settings({**proposed, "revision": current["revision"] + 1})
    return _preview(current, proposed, op, dataset, hashlib.sha256(raw).hexdigest())
