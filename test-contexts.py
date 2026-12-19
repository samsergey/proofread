#!/usr/bin/env python3

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path


BASE = Path(__file__).resolve().parent


def load_json(path):
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def save_json(path, data):
    with path.open("w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")


def read_number(prompt, maximum=None):
    """Целое число или None, если оценка пропущена."""
    while True:
        try:
            value = input(prompt).strip()
        except EOFError:
            return None

        if value.lower() in ("", "s", "skip"):
            return None

        try:
            number = int(value)
        except ValueError:
            print("Введите целое число или нажмите Enter для пропуска.")
            continue

        if number < 0 or (maximum is not None and number > maximum):
            print("Число вне допустимого диапазона.")
            continue

        return number


def validate_test(path):
    test = load_json(path)

    required = (
        "id",
        "review_status",
        "expectation",
        "input_text",
        "expected_errors",
    )
    for field in required:
        if field not in test:
            raise ValueError(f"{path}: отсутствует поле {field!r}")

    if not isinstance(test["id"], str) or not test["id"]:
        raise ValueError(f"{path}: id должен быть непустой строкой")

    if not isinstance(test["input_text"], str):
        raise ValueError(f"{path}: input_text должен быть строкой")

    errors = test["expected_errors"]
    if not isinstance(errors, list):
        raise ValueError(f"{path}: expected_errors должен быть списком")

    expectation = test["expectation"]
    if expectation not in ("no_errors", "errors", "uncertain"):
        raise ValueError(f"{path}: неизвестное expectation: {expectation!r}")

    if expectation == "no_errors" and errors:
        raise ValueError(f"{path}: для no_errors список ошибок должен быть пуст")

    if expectation == "errors" and not errors:
        raise ValueError(f"{path}: для errors нужна хотя бы одна ошибка")

    for error in errors:
        quote = error.get("quote")
        if not isinstance(quote, str) or not quote:
            raise ValueError(f"{path}: у ошибки отсутствует quote")
        if quote not in test["input_text"]:
            raise ValueError(f"{path}: цитата не найдена во входном тексте: {quote!r}")
        if test["input_text"].count(quote) > 1:
            print(f"Предупреждение: цитата встречается несколько раз: {path}")

    return test


def request_model(url, payload, timeout):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", errors="replace")


def main():
    parser = argparse.ArgumentParser(
        description="Сравнение контекстов на утверждённых JSON-тестах."
    )
    parser.add_argument(
        "--contexts",
        nargs="+",
        required=True,
        metavar="FILE",
        help="Файлы контекстов",
    )
    parser.add_argument(
        "--tests",
        nargs="+",
        required=True,
        metavar="FILE",
        help="JSON-файлы тестов",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get(
            "API_URL", "http://127.0.0.1:8080/v1/chat/completions"
        ),
    )
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--max-tokens", type=int, default=800)
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()

# Проверяем все входные файлы до первого запроса.
    try:
        contexts = []
        for name in args.contexts:
            path = BASE / "contexts" / name
            contexts.append((path, path.read_text(encoding="utf-8")))

        tests = []
        seen_ids = set()
        for name in args.tests:
            path = BASE / "tests" / name
            test = validate_test(path)

            if test["id"] in seen_ids:
                raise ValueError(f"Повторяется id теста: {test['id']}")
            seen_ids.add(test["id"])

            if test["review_status"] != "approved":
                print(f"Пропущен неутверждённый тест: {path}")
                continue

            if test["expectation"] == "uncertain":
                print(f"Пропущен спорный тест: {path}")
                continue

            tests.append((path, test))

        if not tests:
            raise ValueError("Нет утверждённых тестов для прогона.")

    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Ошибка входных данных: {error}", file=sys.stderr)
        return 1

    # Результаты могут содержать неопубликованный текст.
    os.umask(0o077)
    results_dir = BASE / "results"
    results_dir.mkdir(mode=0o700, exist_ok=True)

    # Суффикс защищает от совпадения имён при быстрых повторных запусках.
    import tempfile
    run_dir = Path(tempfile.mkdtemp(
        prefix="test-contexts-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-",
        dir=results_dir,
    ))

    settings = {
        "api_url": args.url,
        "temperature": args.temperature,
        "max_tokens": args.max_tokens,
        "timeout_seconds": args.timeout,
        "contexts": [str(path) for path, _ in contexts],
        "tests": [str(path) for path, _ in tests],
    }
    save_json(run_dir / "settings.json", settings)
    print(f"\nРезультаты: {run_dir}")

    # Итоги учитывают только оценённые вручную ответы.
    totals = defaultdict(lambda: {
        "assessed": 0,
        "expected": 0,
        "found": 0,
        "false_remarks": 0,
        "clean_assessed": 0,
        "clean_with_false_remarks": 0,
        "skipped_or_failed": 0,
    })

    records = []
    failed = False

    for context_number, (context_path, context_text) in enumerate(contexts, 1):
        context_key = f"{context_number:02d}-{context_path.name}"

        for test_number, (test_path, test) in enumerate(tests, 1):
            case_dir = run_dir / f"context-{context_number:02d}" / f"test-{test_number:02d}"
            case_dir.mkdir(parents=True)

            # Снимки позволяют восстановить точные входные данные прогона.
            (case_dir / "context.txt").write_text(context_text, encoding="utf-8")
            save_json(case_dir / "test.json", test)

            payload = {
                "messages": [
                    {"role": "system", "content": context_text},
                    {"role": "user", "content": test["input_text"]},
                ],
                "temperature": args.temperature,
                "max_tokens": args.max_tokens,
                "stream": False,
            }
            save_json(case_dir / "request.json", payload)

            print("\n" + "=" * 70)
            print(f"Контекст: {context_path}")
            print(f"Тест:     {test['id']} ({test_path})")
            print("Отправка запроса…", flush=True)

            start = time.monotonic()
            try:
                status, raw = request_model(args.url, payload, args.timeout)
                elapsed = time.monotonic() - start
                (case_dir / "response-raw.txt").write_text(raw, encoding="utf-8")

                if not 200 <= status < 300:
                    raise ValueError(f"HTTP {status}; тело ответа сохранено")

                response = json.loads(raw)
                choice = response["choices"][0]
                answer = choice["message"]["content"]

                if not isinstance(answer, str) or not answer.strip():
                    raise ValueError("Пустой ответ или content не является строкой")

            except (
                    OSError,
                    ValueError,
                    KeyError,
                    IndexError,
                    TypeError,
                    urllib.error.URLError,
                    json.JSONDecodeError,
            ) as error:
                print(f"Ошибка запроса: {error}")
                save_json(case_dir / "error.json", {"error": str(error)})
                totals[context_key]["skipped_or_failed"] += 1
                failed = True
                continue

            (case_dir / "answer.txt").write_text(answer, encoding="utf-8")

            finish_reason = choice.get("finish_reason")
            print(f"\nВремя: {elapsed:.1f} с; finish_reason: {finish_reason}")
            if finish_reason == "length":
                print("ВНИМАНИЕ: ответ, вероятно, обрезан лимитом токенов.")

            print("\n--- Ответ модели ---")
            print(answer)

            print("\n--- Эталон ---")
            print(f"Ожидание: {test['expectation']}")
            for error in test["expected_errors"]:
                print(f"\nОшибка: {error.get('id', '?')}")
                print(f"  Цитата: {error['quote']}")
                print(f"  Замены: {error.get('acceptable_replacements', [])}")
                print(f"  Пояснение: {error.get('explanation', '')}")

            expected_count = len(test["expected_errors"])
            print("\nEnter — пропустить оценку этого ответа.")
            found = read_number(
                f"Сколько ожидаемых ошибок найдено? [0–{expected_count}]: ",
                maximum=expected_count,
            )

            if found is None:
                totals[context_key]["skipped_or_failed"] += 1
                save_json(case_dir / "review.json", {
                    "status": "skipped",
                    "finish_reason": finish_reason,
                })
                continue

            false_remarks = read_number("Сколько необоснованных замечаний? [0 и более]: ")
            if false_remarks is None:
                totals[context_key]["skipped_or_failed"] += 1
                save_json(case_dir / "review.json", {
                    "status": "skipped",
                    "finish_reason": finish_reason,
                })
                continue

            try:
                note = input("Комментарий, если нужен: ").strip()
            except EOFError:
                note = ""

            review = {
                "status": "assessed",
                "expected_count": expected_count,
                "found": found,
                "false_remarks": false_remarks,
                "note": note,
                "finish_reason": finish_reason,
                "elapsed_seconds": round(elapsed, 2),
                "model": response.get("model"),
            }
            save_json(case_dir / "review.json", review)

            total = totals[context_key]
            total["assessed"] += 1
            total["expected"] += expected_count
            total["found"] += found
            total["false_remarks"] += false_remarks

            if test["expectation"] == "no_errors":
                total["clean_assessed"] += 1
                if false_remarks > 0:
                    total["clean_with_false_remarks"] += 1

            records.append({
                "context": str(context_path),
                "test_id": test["id"],
                **review,
            })

    summary = {"contexts": dict(totals), "assessed_records": records}
    save_json(run_dir / "summary.json", summary)

    print("\n" + "=" * 70)
    print("ИТОГИ ПО ОЦЕНЁННЫМ ОТВЕТАМ")

    for context_key, total in totals.items():
        print(f"\n{context_key}")
        print(f"  Оценено ответов: {total['assessed']}")
        print(f"  Пропущено или завершилось ошибкой: {total['skipped_or_failed']}")
        print(f"  Найдено ожидаемых ошибок: {total['found']} из {total['expected']}")
        print(f"  Необоснованных замечаний: {total['false_remarks']}")
        print(
            "  Чистых текстов с ложными замечаниями: "
            f"{total['clean_with_false_remarks']} из {total['clean_assessed']}"
        )

    print(f"\nПодробности: {run_dir}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
