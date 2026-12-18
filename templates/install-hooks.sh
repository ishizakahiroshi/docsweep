#!/usr/bin/env bash
# docsweep pre-commit hook の opt-in 配置スクリプト（POSIX 環境用）。
#
# 何をするか:
#   templates/.githooks/docsweep-check.py を git が読む hooks フォルダの ``pre-commit`` にコピーする
#   （``git rev-parse --git-path hooks``。linked worktree でも共通の hooks フォルダになる）。
#   hook が読む文言辞書 docsweep-check.i18n.json も同じフォルダへコピーする。
#   docsweep を入れていないリポでも動くスタンドアロン hook。
#
#   core.hooksPath を設定済みのリポでは、git はそのフォルダの hook だけを動かす。そこにある
#   既存の hook を上書きしないよう、置かずに止まり、既存の hook から呼ぶ方法を案内する。
#
# 使い方（リポルートで実行）:
#   bash templates/install-hooks.sh
#
# 取り消したい場合:
#   rm "$(git rev-parse --git-path hooks)/pre-commit" "$(git rev-parse --git-path hooks)/docsweep-check.i18n.json"
set -euo pipefail
# 変数のすぐ後に全角文字が続く所は ${VAR} と書く。macOS の /bin/bash や Latin-1 のロケールの
# bash は、続く文字の 1 バイト目を変数名の一部として読み、set -u の「unbound variable」で止まる。

HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$HERE/.githooks/docsweep-check.py"
I18N_SRC="$HERE/.githooks/docsweep-check.i18n.json"
GIT_DIR="$(git rev-parse --git-dir 2>/dev/null || true)"

if [ -z "$GIT_DIR" ]; then
    echo "error: git リポジトリ内で実行してください" >&2
    exit 1
fi
if [ ! -f "$SRC" ]; then
    echo "error: $SRC が見つかりません" >&2
    exit 1
fi
if [ ! -f "$I18N_SRC" ]; then
    echo "error: $I18N_SRC が見つかりません" >&2
    exit 1
fi

HOOKS_PATH="$(git config --get core.hooksPath 2>/dev/null || true)"
if [ -n "$HOOKS_PATH" ]; then
    echo "error: このリポジトリは core.hooksPath（${HOOKS_PATH}）を設定済みです。git はそのフォルダの hook だけを動かすので、ここには置きません。" >&2
    echo "  $SRC と $I18N_SRC をそのフォルダへコピーし、そのフォルダの pre-commit から次の 1 行で呼んでください:" >&2
    echo "    python3 \"$HOOKS_PATH/docsweep-check.py\" || exit 1" >&2
    exit 1
fi

HOOKS_DIR="$(git rev-parse --git-path hooks)"
mkdir -p "$HOOKS_DIR"
DST="$HOOKS_DIR/pre-commit"

if [ -f "$DST" ]; then
    BACKUP="$DST.bak.$(date +%Y%m%d-%H%M%S)"
    mv "$DST" "$BACKUP"
    echo "既存 pre-commit を退避: $BACKUP"
fi

cp "$SRC" "$DST"
chmod +x "$DST"
# hook は隣の辞書を読む（無いと 1 行出して止まる）。辞書は hook の版に合わせるだけなので上書きでよい。
cp "$I18N_SRC" "$HOOKS_DIR/docsweep-check.i18n.json"
echo "docsweep pre-commit hook を配置しました: $DST"
echo "（取り消す場合: rm ${DST}）"
