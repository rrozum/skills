"""Build and process a resumable queue of OpenSpec requirement traces."""

import argparse
import json
from pathlib import Path
import re
from string import Template
import subprocess
import sys
import tempfile


HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$")
FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")


def read_spec(path, source):
    requirements = []
    requirement = None
    scenario = None
    operation = ""
    fence = ""
    comment = False

    for number, raw_line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        heading = None
        marker = FENCE.match(raw_line) if not comment else None
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        elif marker:
            fence = marker[1]
        else:
            line = raw_line
            if comment:
                _, end, line = line.partition("-->")
                if not end:
                    continue
                comment = False
            line = re.sub(r"<!--.*?-->", "", line)
            if "<!--" in line:
                line = line.split("<!--", 1)[0]
                comment = True
            heading = HEADING.match(line)

        if heading:
            level = len(heading[1])
            title = re.sub(r"[ \t]+#+$", "", heading[2]).strip()
            location = f"{source}:{number}"
            if title.startswith("Requirement:"):
                name = title.removeprefix("Requirement:").strip()
                if level != 3 or not name:
                    raise ValueError(f"{location}: нужен заголовок ### Requirement: <название>")
                requirement = {
                    "title": name, "source": location, "operation": operation,
                    "body": [], "scenarios": [],
                }
                requirements.append(requirement)
                scenario = None
                continue
            if title.startswith("Scenario:"):
                name = title.removeprefix("Scenario:").strip()
                if level != 4 or not name or requirement is None:
                    raise ValueError(f"{location}: нужен #### Scenario: <название> внутри Requirement")
                scenario = {"title": name, "source": location, "body": []}
                requirement["scenarios"].append(scenario)
                continue
            if level <= 3:
                requirement = None
                scenario = None
                if level <= 2:
                    operation = title if title.endswith(" Requirements") and level == 2 else ""

        if requirement is not None:
            target = scenario if scenario is not None else requirement
            target["body"].append(raw_line)

    if not requirements:
        raise ValueError(f"{source}: не найдено ни одного Requirement")
    for item in requirements:
        item["body"] = "\n".join(item["body"]).strip()
        for index, entry in enumerate(item["scenarios"], 1):
            entry["id"] = f"S{index}"
            entry["body"] = "\n".join(entry["body"]).strip()
    return requirements


def inventory(inputs, root):
    files = set()
    for raw_path in inputs:
        path = Path(raw_path).resolve()
        if path.is_dir():
            specs = list(path.rglob("spec.md"))
            if not specs:
                raise ValueError(f"{path}: нет файлов spec.md")
            files.update(specs)
        elif path.is_file():
            files.add(path)
        else:
            raise ValueError(f"Файл или папка не найдены: {path}")

    requirements = []
    for path in sorted(files):
        source = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.as_posix()
        requirements.extend(read_spec(path, source))
    for index, item in enumerate(requirements, 1):
        item["id"] = f"R{index}"
    return requirements


def save_checkpoint(path, state):
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as temporary:
        checkpoint = Path(temporary.name)
        try:
            json.dump(state, temporary, ensure_ascii=False, indent=2)
            temporary.write("\n")
        except BaseException:
            temporary.close()
            checkpoint.unlink()
            raise
    try:
        checkpoint.replace(path)
    finally:
        checkpoint.unlink(missing_ok=True)


def pending(state):
    return [item for item in state["requirements"] if item["id"] not in state["results"]]


def prompt(item):
    result_ids = [scenario["id"] for scenario in item["scenarios"]] or ["requirement"]
    shape = {
        "id": item["id"],
        "steps": ["Класс::метод и действие со ссылкой на код"],
        "results": dict.fromkeys(result_ids, "[Наблюдаемый результат](evidence.md#раздел)"),
    }
    template_path = Path(__file__).with_name("trace_prompt.md")
    template = Template(template_path.read_text(encoding="utf-8"))
    return template.substitute(
        requirement=json.dumps(item, ensure_ascii=False, indent=2),
        response_example=json.dumps(shape, ensure_ascii=False, indent=2),
    ).rstrip()


def one_line(value):
    return isinstance(value, str) and bool(value.strip()) and value.splitlines() == [value]


def record(path, state, item, raw_result):
    result = json.loads(raw_result)
    if not isinstance(result, dict) or result.get("id") != item["id"]:
        raise ValueError(f"Ожидается JSON с id {item['id']}")
    steps = result.get("steps")
    if not isinstance(steps, list) or not steps or not all(map(one_line, steps)):
        raise ValueError(f"{item['id']}: steps должен содержать непустые однострочные шаги")
    expected = [scenario["id"] for scenario in item["scenarios"]] or ["requirement"]
    results = result.get("results")
    if not isinstance(results, dict) or results.keys() != set(expected):
        raise ValueError(f"{item['id']}: ожидаются результаты для {', '.join(expected)}")
    if not all(map(one_line, results.values())):
        raise ValueError(f"{item['id']}: результаты должны быть непустыми и однострочными")
    state["results"][item["id"]] = {"steps": steps, "results": results}
    save_checkpoint(path, state)


def render(state):
    remaining = pending(state)
    if remaining:
        ids = ", ".join(item["id"] for item in remaining[:10])
        raise ValueError(f"Осталось требований: {len(remaining)}. Ближайшие: {ids}")
    for item in state["requirements"]:
        result = state["results"][item["id"]]
        scenarios = item["scenarios"]
        if scenarios:
            outcomes = "; ".join(
                f"{scenario['title']}: {result['results'][scenario['id']]}"
                for scenario in scenarios
            )
        else:
            outcomes = result["results"]["requirement"]
        print(" → ".join([item["title"], *result["steps"], outcomes]), end="\n\n")


def main():
    parser = argparse.ArgumentParser(description="Очередь трейсов OpenSpec")
    parser.add_argument("checkpoint", type=Path, help="Путь к JSON с очередью и результатами")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("init").add_argument("specs", nargs="+")
    commands.add_parser("next")
    commands.add_parser("record").add_argument("response", type=Path)
    commands.add_parser("run").add_argument("runner", nargs=argparse.REMAINDER)
    commands.add_parser("render")
    args = parser.parse_args()

    path = args.checkpoint.resolve()
    if args.action == "init":
        root = Path.cwd()
        requirements = inventory(args.specs, root)
        state = {"root": str(root), "requirements": requirements, "results": {}}
        with path.open("x", encoding="utf-8") as file:
            json.dump(state, file, ensure_ascii=False, indent=2)
            file.write("\n")
        scenarios = sum(len(item["scenarios"]) for item in requirements)
        print(f"Требований: {len(requirements)}. Сценариев: {scenarios}.")
        return

    state = json.loads(path.read_text(encoding="utf-8"))
    remaining = pending(state)
    if args.action == "render":
        render(state)
    elif args.action == "run":
        command = args.runner
        if command[:1] == ["--"]:
            command = command[1:]
        if not command:
            raise ValueError("Укажи команду агента после run --")
        for item in remaining:
            print(f"{item['id']}: {item['title']}", file=sys.stderr, flush=True)
            response = subprocess.run(
                command, cwd=state["root"], input=prompt(item), stdout=subprocess.PIPE,
                encoding="utf-8", check=True,
            )
            record(path, state, item, response.stdout)
    elif not remaining:
        if args.action == "record":
            raise ValueError("Все требования уже обработаны")
        print("Все требования обработаны. Собери отчет командой render.")
    elif args.action == "next":
        print(prompt(remaining[0]))
    else:
        record(path, state, remaining[0], args.response.read_text(encoding="utf-8-sig"))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        sys.exit(1)
