"""Ringkas output alat rilis tanpa membocorkan detail server ke log publik."""
import json
import sys


def json_objects(text):
    decoder, index, found = json.JSONDecoder(), 0, []
    while (index := text.find("{", index)) != -1:
        try:
            value, index = decoder.raw_decode(text, index)
            found.append(value)
        except ValueError:
            index += 1
    return [item for item in found if isinstance(item, dict)]


def main():
    text = open(sys.argv[1], encoding="utf-8", errors="replace").read()
    dry_run = sys.argv[2] == "true"
    objects = json_objects(text)
    plan = next((item for item in objects if "risk" in item or "status" in item), {})
    released = next((item for item in objects if "released" in item), {})
    files = plan.get("files") or []
    if plan.get("status") == "no_runtime_changes":
        print("Tidak ada perubahan di app/; tidak ada yang di-deploy")
    elif released:
        print(f"Deploy selesai: risiko {plan.get('risk')}, {len(files)} file, gate {released.get('gate_seconds')} detik")
    elif dry_run and plan:
        print(f"Dry-run: risiko {plan.get('risk')}, {len(files)} file, "
              f"{len(plan.get('tests') or [])} test, browser {'ya' if plan.get('browser') else 'tidak'}")
    else:
        print("Rilis selesai")


if __name__ == "__main__":
    main()
