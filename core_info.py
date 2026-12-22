"""Generate a small Lua 5.1 GameInfo view from a sealed Gameplay database."""
from contextlib import closing
from io import StringIO
import math
from pathlib import Path
import re
import sqlite3


# Consume comments and string literals before looking inside them for requests.
_TOKEN = re.compile(
    r"""(?:--)?\[(=*)\[.*?\]\1\]|--[^\r\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'"""
    r"""|\bGameInfo\s*(?:\.\s*([A-Za-z_]\w*)|\[\s*['"]([A-Za-z_]\w*)['"]\s*\])"""
    r"""|\b(GlobalParameters)\b""", re.DOTALL)
_ESCAPE = re.compile(r'["\\\x00-\x1f\x7f]')


def _literal(value, boolean=False):
    if value is None:
        return "nil"
    if boolean and value in (0, 1):
        return "true" if value else "false"
    if isinstance(value, str):
        return '"' + _ESCAPE.sub(lambda m: "\\%03d" % ord(m[0]), value) + '"'
    if isinstance(value, int) or isinstance(value, float) and math.isfinite(value):
        return repr(value)
    raise ValueError(f"Unsupported Gameplay cell of type {type(value).__name__}")


# The rows are compact positional vectors. Only accessed rows acquire a proxy.
# The outer table, each collection and each row reject normal Lua assignments.
_START = """do
local function deny() error("GameInfo is read-only", 2) end
local function view(index, iter)
    return setmetatable({}, {__index=index, __call=iter, __newindex=deny, __metatable=false})
end
local tables = {}
local function install(name, primary, fields, rows)
    local cols, aliases = {}, {}
    local cache = setmetatable({}, {__mode="v"})
    for i, field in ipairs(fields) do cols[field] = i end
    for i, row in ipairs(rows) do
        if primary and row[primary] ~= nil then aliases[row[primary]] = i end
        if cols.Hash and row[cols.Hash] ~= nil then aliases[row[cols.Hash]] = i end
    end
    local function get(i)
        local row = rows[i]
        if row == nil then return nil end
        local proxy = cache[i]
        if not proxy then
            proxy = view(function(_, field)
                if field == "Index" then return i - 1 end
                return row[cols[field]]
            end)
            cache[i] = proxy
        end
        return proxy
    end
    tables[name] = view(function(_, key)
        if type(key) == "number" and rows[key + 1] then return get(key + 1) end
        return get(aliases[key])
    end, function(_, ...)
        local filter = ...
        assert(select("#",...) == 0 or (select("#",...) == 1 and type(filter) == "table"),
               "GameInfo requires one equality table: " .. name)
        local match = {}
        for k,v in pairs(filter or {}) do
            assert(cols[k] or k=="Index", "Unknown GameInfo field: " .. tostring(k))
            match[k]=v
        end
        local i = 0
        return function()
            while i<#rows do
                i=i+1
                local row,ok=get(i),true
                for k,v in pairs(match) do
                    if row[k]~=v then ok=false; break end
                end
                if ok then return row end
            end
        end
    end)
    if name == "GlobalParameters" then
        GlobalParameters = view(function(_, key)
            local row = rows[aliases[key]]
            if row then
                local value = row[cols.Value]
                return tonumber(value) or value
            end
        end)
    end
end
"""


def _emit(db, out, name, have_types):
    # Names are restricted to literal identifiers by _TOKEN.
    info = db.execute(f'PRAGMA table_info("{name}")').fetchall()
    if not info:
        raise ValueError(f"GameInfo.{name} absent from Gameplay archive")
    fields = [c[1] for c in info]
    booleans = [c[2].upper() in ("BOOL", "BOOLEAN") for c in info]
    primary = [i for i, c in enumerate(info) if c[5]]
    key = primary[0] if len(primary) == 1 else None
    select, join = "r.*", ""
    if have_types and key is not None and fields[key].endswith("Type") and "Hash" not in fields:
        column = fields[key].replace('"', '""')
        select += ", t.Hash"
        join = f' LEFT JOIN Types AS t ON t.Type=r."{column}"'
        fields.append("Hash")
        booleans.append(False)
    pk = "nil" if key is None else str(key + 1)
    out.write(f'install("{name}",{pk},{{' + ",".join(map(_literal, fields)) + "},(function() return {\n")
    # Dense zero-based indices follow rowid order even after a mod deletes rows.
    for row in db.execute(f'SELECT {select} FROM "{name}" AS r{join} ORDER BY r.rowid'):
        out.write("{" + ",".join(map(_literal, row, booleans)) + "},\n")
    out.write("} end)())\n")


def build_info(gameplay: Path, scripts: list[str]) -> str:
    """Project literal GameInfo.Table / GameInfo["Table"] requests in Lua sources.

    For dynamic table names, include a literal request in the probe. Rows with
    composite keys support enumeration and index lookup only. No Python or DB
    access is required when the returned chunk runs in HKS.
    """
    requested = {m[2] or m[3] or m[4] for source in scripts for m in _TOKEN.finditer(source)}
    requested.discard(None)
    source = gameplay.resolve(strict=True)
    if any(Path(str(source) + s).exists() for s in ("-wal", "-journal")):
        raise ValueError("GameInfo requires a sealed Gameplay archive without sidecars")
    out = StringIO()
    out.write(_START)
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        have_types = {"Type", "Hash"} <= {c[1] for c in db.execute("PRAGMA table_info(Types)")}
        for table in sorted(requested):
            _emit(db, out, table, have_types)
    out.write("GameInfo = view(tables)\nend\n")
    return out.getvalue()
