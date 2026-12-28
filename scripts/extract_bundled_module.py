#!/usr/bin/env python3
"""从上游发布的 APK 里提取内置站源模块（go:embed 进 libduanju_core.so 的明文）。

上游的内置模块仓库是私有的，只能从发布产物里取回：
manifest.json 是一段完整 JSON，main.js 是一段以 module.exports 结尾的脚本，
两者在 .so 的只读数据段里以 0x00 填充分隔，未加密。

用法：
    python scripts/extract_bundled_module.py --apk app.apk --module hongguo --out vendor/hongguo
"""
import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

ABI_ORDER = ('arm64-v8a', 'armeabi-v7a', 'x86_64')


def find_library(archive: zipfile.ZipFile) -> str:
    names = set(archive.namelist())
    for abi in ABI_ORDER:
        name = f'lib/{abi}/libduanju_core.so'
        if name in names:
            return name
    raise SystemExit('APK 里找不到 libduanju_core.so')


def extract_manifest(so: bytes, module: str) -> bytes:
    """定位 `{ "id": "<module>" ... }` 并用花括号匹配取出完整 JSON。"""
    marker = f'"id": "{module}"'.encode()
    position = so.find(marker)
    while position != -1:
        start = so.rfind(b'{', max(0, position - 200), position)
        if start == -1:
            position = so.find(marker, position + 1)
            continue
        depth = 0
        in_string = False
        escaped = False
        index = start
        while index < len(so):
            char = so[index:index + 1]
            if in_string:
                if escaped:
                    escaped = False
                elif char == b'\\':
                    escaped = True
                elif char == b'"':
                    in_string = False
            elif char == b'"':
                in_string = True
            elif char == b'{':
                depth += 1
            elif char == b'}':
                depth -= 1
                if depth == 0:
                    raw = so[start:index + 1]
                    try:
                        manifest = json.loads(raw)
                    except json.JSONDecodeError:
                        break
                    if manifest.get('id') == module:
                        return raw
                    break
            index += 1
        position = so.find(marker, position + 1)
    raise SystemExit(f'SO 里找不到模块 {module} 的 manifest.json')


def extract_script(so: bytes, module: str) -> bytes:
    """定位以 module.exports 结尾、前后被 0x00 包围的脚本块。"""
    marker = b'module.exports'
    position = so.find(marker)
    while position != -1:
        start = so.rfind(b'\x00', max(0, position - 400_000), position) + 1
        end = so.find(b'\x00', position)
        if start > 0 and end != -1:
            raw = so[start:end]
            if raw.startswith((b'const ', b'//', b'/*')):
                return raw
        position = so.find(marker, position + 1)
    raise SystemExit(f'SO 里找不到模块 {module} 的 main.js')


def main() -> int:
    parser = argparse.ArgumentParser(description='从上游 APK 提取内置站源模块')
    parser.add_argument('--apk', type=Path, required=True)
    parser.add_argument('--module', default='hongguo')
    parser.add_argument('--out', type=Path, required=True)
    options = parser.parse_args()

    with zipfile.ZipFile(options.apk) as archive:
        library = archive.read(find_library(archive))

    manifest_raw = extract_manifest(library, options.module)
    script_raw = extract_script(library, options.module)
    try:
        manifest = json.loads(manifest_raw)
    except json.JSONDecodeError as error:
        raise SystemExit(f'manifest.json 解析失败：{error}') from error

    options.out.mkdir(parents=True, exist_ok=True)
    (options.out / 'manifest.json').write_bytes(manifest_raw)
    (options.out / 'main.js').write_bytes(script_raw)
    for name, raw in (('manifest.json', manifest_raw), ('main.js', script_raw)):
        print(f'{name} {len(raw)} {hashlib.sha256(raw).hexdigest()}')
    print(f'模块 {manifest["id"]} {manifest.get("version", "")} 已写入 {options.out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
