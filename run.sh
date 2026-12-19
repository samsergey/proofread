#!/usr/bin/env bash

set -u
set -o pipefail

# Можно переопределить перед запуском через переменные окружения.
API_URL="${API_URL:-http://127.0.0.1:8080/v1/chat/completions}"
MAX_TOKENS="${MAX_TOKENS:-800}"
TEMPERATURE="${TEMPERATURE:-0}"
TIMEOUT="${TIMEOUT:-600}"

# Каталоги определяются относительно расположения скрипта.
BASE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

for cmd in jq curl; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        printf 'Не найдена команда: %s\n' "$cmd" >&2
        exit 1
    fi
done

shopt -s nullglob
contexts=("$BASE_DIR"/contexts/*.txt)
tests=("$BASE_DIR"/tests/*.tex)

if (( ${#contexts[@]} == 0 || ${#tests[@]} == 0 )); then
    echo "Нужен хотя бы один файл contexts/*.txt и tests/*.tex" >&2
    exit 1
fi

# mktemp исключает перезапись результатов другого запуска.
mkdir -p "$BASE_DIR/results"
run_dir="$(mktemp -d "$BASE_DIR/results/run-$(date +%Y%m%d-%H%M%S)-XXXXXX")"

# Ограничим доступ к запросам и ответам: в них может быть авторский текст.
chmod 700 "$run_dir"
umask 077

printf 'Результаты: %s\n' "$run_dir"

cat > "$run_dir/settings.txt" <<EOF
Дата: $(date -Is)
API_URL: $API_URL
temperature: $TEMPERATURE
max_tokens: $MAX_TOKENS
timeout_seconds: $TIMEOUT
EOF

failed=0

for context in "${contexts[@]}"; do
    context_name="$(basename "$context" .txt)"

    for test_file in "${tests[@]}"; do
        test_name="$(basename "$test_file" .tex)"
        case_dir="$run_dir/$context_name/$test_name"

        mkdir -p "$case_dir"

        # Сохраняем именно те файлы, которые использованы в запросе.
        cp -- "$context" "$case_dir/context.txt"
        cp -- "$test_file" "$case_dir/input.tex"

        printf '\nЗапрос: %s / %s\n' "$context_name" "$test_name"

        if ! jq -n \
            --rawfile context "$case_dir/context.txt" \
            --rawfile text "$case_dir/input.tex" \
            --argjson temperature "$TEMPERATURE" \
            --argjson max_tokens "$MAX_TOKENS" \
            '{
                messages: [
                    {role: "system", content: $context},
                    {role: "user", content: $text}
                ],
                temperature: $temperature,
                max_tokens: $max_tokens,
                stream: false
            }' > "$case_dir/request.json"
        then
            echo "  Ошибка формирования JSON." >&2
            failed=1
            continue
        fi

        # HTTP-код и тело ответа сохраняются даже при ошибке сервера.
        if http_code="$(
            curl -sS \
                --connect-timeout 10 \
                --max-time "$TIMEOUT" \
                -o "$case_dir/response.json" \
                -w '%{http_code}' \
                -H 'Content-Type: application/json' \
                --data-binary @"$case_dir/request.json" \
                "$API_URL" \
                2> "$case_dir/curl-error.txt"
        )"; then
            printf '%s\n' "$http_code" > "$case_dir/http-status.txt"
        else
            printf '%s\n' "${http_code:-000}" > "$case_dir/http-status.txt"
            echo "  Ошибка соединения или превышено время ожидания." >&2
            failed=1
            continue
        fi

        if [[ "$http_code" != 2?? ]]; then
            printf '  Ошибка HTTP: %s; тело сохранено в response.json\n' \
                "$http_code" >&2
            failed=1
            continue
        fi

        # Проверяем не только HTTP, но и структуру ответа.
        if ! jq -e '
            .choices[0].message.content | type == "string"
        ' "$case_dir/response.json" >/dev/null 2>&1; then
            echo "  Неожиданный формат ответа; проверьте response.json." >&2
            failed=1
            continue
        fi

        jq -r '.choices[0].message.content' \
            "$case_dir/response.json" > "$case_dir/answer.txt"

        jq -r '
            "  finish_reason: \(.choices[0].finish_reason // "не указан")",
            "  prompt_ms: \(.timings.prompt_ms // "нет данных")",
            "  predicted_ms: \(.timings.predicted_ms // "нет данных")",
            "  completion_tokens: \(.usage.completion_tokens // "нет данных")",
            "  model: \(.model // "не указана")"
        ' "$case_dir/response.json" | tee "$case_dir/summary.txt"
    done
done

printf '\nГотово. Результаты: %s\n' "$run_dir"

if (( failed )); then
    echo "Некоторые запросы завершились ошибкой. Проверьте файлы результатов." >&2
    exit 1
fi
