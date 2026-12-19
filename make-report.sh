#!/usr/bin/env bash

set -u
set -o pipefail

if ! command -v jq >/dev/null 2>&1; then
    echo "Ошибка: не найден jq." >&2
    exit 1
fi

# Скрипт запускается непосредственно из каталога прогона.
run_dir="$PWD"

shopt -s nullglob
requests=( */*/request.json )

if (( ${#requests[@]} == 0 )); then
    echo "В текущем каталоге не найдены результаты */*/request.json." >&2
    echo "Перейдите в каталог results/run-... и повторите запуск." >&2
    exit 1
fi

# Отчёт может содержать неопубликованный авторский текст.
umask 077
tmp_file="$(mktemp "$run_dir/.report.XXXXXXXX")" || exit 1
trap 'rm -f -- "$tmp_file"' EXIT

write_report() {
    printf 'ОТЧЁТ О ТЕСТИРОВАНИИ МОДЕЛИ\n'
    printf 'Каталог прогона: %s\n' "$run_dir"
    printf 'Отчёт создан: %s\n' "$(date -Is)"
    printf 'Количество запросов: %s\n' "${#requests[@]}"

    printf '\n============================================================\n'
    printf 'НАСТРОЙКИ ПРОГОНА\n'
    printf '============================================================\n\n'

    if [[ -f settings.txt ]]; then
        cat -- settings.txt
    else
        printf 'Файл settings.txt отсутствует.\n'
    fi

    for request in "${requests[@]}"; do
        case_dir="${request%/request.json}"
        context_name="${case_dir%%/*}"
        test_name="${case_dir#*/}"

        printf '\n\n'
        printf '############################################################\n'
        printf 'КОНТЕКСТ: %s\n' "$context_name"
        printf 'ТЕСТ:     %s\n' "$test_name"
        printf '############################################################\n'

        printf '\n--- СИСТЕМНАЯ ИНСТРУКЦИЯ ---\n\n'
        if ! jq -r '
            [.messages[]? | select(.role == "system") | .content] | join("\n")
        ' "$request"; then
            printf '[Не удалось прочитать инструкцию из request.json]\n'
        fi

        printf '\n--- ОТПРАВЛЕННЫЙ ТЕКСТ ---\n\n'
        if ! jq -r '
            [.messages[]? | select(.role == "user") | .content] | join("\n")
        ' "$request"; then
            printf '[Не удалось прочитать текст из request.json]\n'
        fi

        printf '\n--- ПАРАМЕТРЫ ЗАПРОСА ---\n\n'
        if ! jq '
            del(.messages)
        ' "$request"; then
            printf '[Не удалось прочитать параметры запроса]\n'
        fi

        printf '\n--- HTTP-СТАТУС ---\n\n'
        if [[ -f "$case_dir/http-status.txt" ]]; then
            cat -- "$case_dir/http-status.txt"
        else
            printf 'Не сохранён; запрос мог не завершиться.\n'
        fi

        if [[ -s "$case_dir/curl-error.txt" ]]; then
            printf '\n--- СООБЩЕНИЕ CURL ---\n\n'
            cat -- "$case_dir/curl-error.txt"
        fi

        if [[ ! -s "$case_dir/response.json" ]]; then
            printf '\n--- ОТВЕТ ---\n\n'
            printf 'Ответ отсутствует или пуст.\n'
            continue
        fi

        if ! jq -e . "$case_dir/response.json" >/dev/null 2>&1; then
            printf '\n--- ОТВЕТ: НЕ ЯВЛЯЕТСЯ JSON ---\n\n'
            cat -- "$case_dir/response.json"
            printf '\n'
            continue
        fi

        printf '\n--- МЕТАДАННЫЕ ОТВЕТА ---\n\n'
        jq '{
            model,
            system_fingerprint,
            finish_reason: .choices[0].finish_reason,
            usage,
            timings,
            error
        }' "$case_dir/response.json"

        printf '\n--- ОТВЕТ МОДЕЛИ ---\n\n'
        jq -r '
            if (.choices[0].message.content | type) == "string" then
                .choices[0].message.content
            else
                "[Текст ответа отсутствует; см. метаданные и поле error.]"
            end
        ' "$case_dir/response.json"
    done

    printf '\n\n============================================================\n'
    printf 'КОНЕЦ ОТЧЁТА\n'
    printf '============================================================\n'
}

if ! write_report > "$tmp_file"; then
    echo "Не удалось сформировать отчёт." >&2
    exit 1
fi

mv -f -- "$tmp_file" "$run_dir/report.txt" || exit 1
trap - EXIT

printf 'Отчёт создан: %s/report.txt\n' "$run_dir"
