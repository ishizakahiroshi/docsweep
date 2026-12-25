"""設定の層: ① CLI フラグ > ② プロジェクト .docsweep.yaml > ③ グローバル ~/.docsweep/config.yaml。

グローバルだけ書けば体感 1 層。.docsweep.yaml は置いた時だけ部分上書きで効く。
states / types は単一正本で、ここから検出・archive 可否・概要抽出・stale 判定を導出する。
"""

from __future__ import annotations

import copy
import os
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PureWindowsPath
from typing import cast

import yaml

from .doc_vocab import heading, heading_variants
from .i18n import DEFAULT_LANG, t
from .states import StateModel, build_state_model

GLOBAL_CONFIG_PATH = Path.home() / ".docsweep" / "config.yaml"
PROJECT_CONFIG_NAME = ".docsweep.yaml"

# プロジェクト境界マーカー（最寄りの祖先がこれを持てばそこがプロジェクト）。
# 決め打ちのフォルダ構成に依存せず、開発者が既に定義済みの実体で判定する。
DEFAULT_PROJECT_MARKERS = [".git", ".docsweep.yaml", "package.json", "pyproject.toml"]

# AI が作業文書を置く queue。既定値は従来の docs/local/ を維持する。
DEFAULT_WORK_DIR = "docs/local"
WORK_POLICIES = frozenset({"private", "shared"})
SECRET_POLICIES = frozenset({"block", "warn", "off"})
PROVENANCE_MANAGERS = frozenset({"docsweep", "repo", "disabled"})
RELEASE_TRACKING_MODES = frozenset({"enabled", "disabled"})
ARCHIVE_PARTITIONS = frozenset({"flat", "release"})
ARCHIVE_LAYOUTS = frozenset({"flat", "mirror"})
RELEASE_ARCHIVE_GROUPS = frozenset({"patch", "minor", "major"})
RELEASE_TAG_PREFIXES = frozenset({"v", "none", "optional"})


@dataclass(frozen=True)
class ReleaseTrackingConfig:
    """Effective release metadata policy for one project.

    ``mode=None`` means that the feature is not configured.  This is kept
    distinct from ``disabled`` so diagnostics can tell an unconfigured legacy
    project apart from a project that intentionally opted out.
    """

    mode: str | None = None
    tag_pattern: str = "semver"
    archive_group_by: str = "minor"
    default_target: str | None = None
    include_prerelease: bool = False
    tag_prefix: str = "v"

    @property
    def enabled(self) -> bool:
        return self.mode == "enabled"


@dataclass(frozen=True)
class TypeDef:
    """ユーザー定義可能な種別（標準の作業 type と legacy type は内蔵）。"""

    name: str
    pattern: str  # ファイル名グロブ（例 "plan_*.md"）
    sections: tuple[str, ...]  # 必須セクション見出し（"## " は除いた本文）
    summary_section: str  # 概要抽出に使うセクション名
    stale_days: int
    archive_dir: str | None = None  # type 別 archive 先（None なら全体設定を使う）


@dataclass(frozen=True)
class TemplateSection:
    """生成する作業 MD へ追加するプロジェクト固有の本文節。"""

    heading: str
    body: str


_PLAN_SECTIONS = ("context", "summary")
_BUGFIX_SECTIONS = (
    "context", "symptoms", "root_cause", "fix", "changed_files", "verification", "notes",
)
_PENDING_SECTIONS = ("summary", "pending_reason", "resume_when")


def _canonical_heading(key: str) -> str:
    # TypeDef の見出しは既定の言語（i18n.DEFAULT_LANG）の表記を識別子として持つ。解析側は
    # doc_vocab.variants() で全言語の表記を受け付ける（summary_section の "Summary" は
    # "概要" の文書にも当たる）。
    return heading(key, DEFAULT_LANG)


def _canonical_headings(keys: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(_canonical_heading(key) for key in keys)


DEFAULT_TYPES: tuple[TypeDef, ...] = (
    TypeDef("plan", "plan_*.md", _canonical_headings(("summary",)), _canonical_heading("summary"), 90),
    TypeDef(
        "bugfix", "bugfix_*.md", _canonical_headings(_BUGFIX_SECTIONS[1:]),
        _canonical_heading("symptoms"), 30,
    ),
    TypeDef(
        "pending", "pending_*.md", _canonical_headings(_PENDING_SECTIONS),
        _canonical_heading("summary"), 180,
    ),
    # Legacy release records. New releases use plan_release-*; keep this type so historical
    # manual_release-* files remain scannable and archivable during migration.
    TypeDef("manual_release", "manual_release-*.md", (), "", 180),
    # session-recap（振り返り）: docs/local に置く記録 md。archive_with_release で release 時に道連れ archive。
    TypeDef("recap", "recap_*.md", (), "", 180),
    # HTML 生成物（design-html / review-sheet skill から）。frontmatter を書けないので
    # 先頭に <!--docsweep-meta ... --> を置いてもらう運用。命名は plan_/bugfix_ と対称:
    # design_<topic>_YYYY-MM-DD.html / mockup_..._.html / review_..._.html / incident_..._.html
    TypeDef("design", "design_*.html", (), "", 180),
    TypeDef("mockup", "mockup_*.html", (), "", 180),
    TypeDef("review-sheet", "review_*.html", (), "", 180),
    TypeDef("incident", "incident_*.html", (), "", 60),
)


# template_sections で使えない（既定の節と重なる）見出し。日本語・英語どちらの文書も
# 作れるので、両方の表記を予約する。
DEFAULT_TEMPLATE_SECTION_HEADINGS: dict[str, frozenset[str]] = {
    doc_type: frozenset(name for key in keys for name in heading_variants(key))
    for doc_type, keys in (
        ("plan", _PLAN_SECTIONS),
        ("bugfix", _BUGFIX_SECTIONS),
        ("pending", _PENDING_SECTIONS),
    )
}


DEFAULT_DUE_OFFSET_DAYS: dict[str, int] = {
    "plan": 7,
    "pending": 14,
    "plan_watching": 3,
    "bugfix_watching": 3,
}


# C2: `docsweep stale` のしきい値（review_status 別の経過日数）。``.docsweep.yaml`` の
# ``stale_thresholds:`` ブロックで上書き可能。draft / review は前倒し検知、published は
# 「再レビューが必要になる日数」。
DEFAULT_STALE_THRESHOLDS: dict[str, int] = {
    "draft": 14,
    "review": 7,
    "published": 90,
}


# C1（wings）: SQLite 索引が走査するプロジェクトルートのグロブパターン群。
# ``projects.search_paths`` 未設定なら従来通り ``roots`` を使うフォールバック動作。
DEFAULT_SEARCH_EXCLUDE: tuple[str, ...] = (
    "**/node_modules/**",
    "**/.venv/**",
    "**/venv/**",
    "**/__pycache__/**",
    "**/.git/**",
    "**/archive-vault/**",
)


@dataclass
class Config:
    roots: list[Path] = field(default_factory=list)
    profiles: dict[str, list[Path]] = field(default_factory=dict)
    archive_dir: str = "archive"
    # 作業文書の配置先。相対値は project_dir 基準で解決する。
    work_dir: str = DEFAULT_WORK_DIR
    work_policy: str = "private"
    secret_policy: str = "block"
    ignore: list[str] = field(default_factory=list)
    use_gitignore: bool = True
    types: list[TypeDef] = field(default_factory=lambda: list(DEFAULT_TYPES))
    # `template_sections` は type ごとの追加本文節。global を基底に project が重なる。
    template_sections: dict[str, tuple[TemplateSection, ...]] = field(default_factory=dict)
    template_sections_base: dict[str, tuple[TemplateSection, ...]] | None = field(
        default=None, repr=False
    )
    state_model: StateModel = field(default_factory=StateModel)
    project_markers: list[str] = field(default_factory=lambda: list(DEFAULT_PROJECT_MARKERS))
    # 設定に書いた ``lang``（書いていなければ None）。文書の言語は ``document_lang()`` で引く。
    lang: str | None = None
    # ``lang`` を global / project のどちらかで書いたか。表示言語（docsweep.i18n）は
    # 明示されたときだけ設定の値を使い、書いていなければ環境変数と OS から決める。
    lang_explicit: bool = False
    # 期日（due）まわりの設定。.docsweep.yaml の ``due:`` ブロックから上書き可。
    # 既定: postpone_warn=3 / postpone_alert=5（services/due.py の warning しきい値）。
    # default_offset_days は ``docsweep new`` のテンプレ生成と AI ショートカット用初期値。
    due_warn_threshold: int = 3
    due_alert_threshold: int = 5
    due_default_offset_days: dict[str, int] = field(
        default_factory=lambda: dict(DEFAULT_DUE_OFFSET_DAYS)
    )
    # 習慣メトリクス（streak / 今週の片付け件数）の表示可否（UX W4 / P20）。
    # false で完全に無効（記録も表示もしない）。DOCSWEEP_METRICS=0 でも切れる。
    metrics_enabled: bool = True
    # 一括破壊操作の 2 段階確認しきい値（UX W4 / P59）。
    # 対象件数がこの値以上のとき、Web は typed confirm を要求し、CLI は --yes を要求する。
    # 0 以下にすると常に要求する。既定 20（それ未満は従来どおり 1 段階）。
    bulk_confirm_threshold: int = 20
    # C2 で追加: 任意の tag 語彙宣言（補完候補に使う・宣言外は warn する未来拡張用）。
    known_tags: list[str] = field(default_factory=list)
    # C2 で追加: `docsweep stale` の review_status 別しきい値（日数）。
    stale_thresholds: dict[str, int] = field(
        default_factory=lambda: dict(DEFAULT_STALE_THRESHOLDS)
    )
    # C2 で追加: `docsweep config user.name` / `user.email` のユーザー設定。
    # ``~/.docsweep/config.yaml`` の ``user:`` ブロックから読み、Web UI と CLI で共有する。
    user_name: str | None = None
    user_email: str | None = None
    # C1 (wings): SQLite 索引が再帰走査するルート群のグロブパターン。
    # 例: ["D:/dev/github/public/*", "D:/dev/github/private/*"]  # doxguard: allow D:/dev; secrets-scan: allow
    # 未設定の場合は索引機能は ``roots`` をフォールバック走査する。
    search_paths: list[str] = field(default_factory=list)
    search_exclude: list[str] = field(default_factory=lambda: list(DEFAULT_SEARCH_EXCLUDE))
    # workspace migration の対象 root / 追加除外。製品既定では空で、明示設定時だけ使う。
    workspace_roots: list[str] = field(default_factory=list)
    workspace_exclude: list[str] = field(default_factory=list)
    # C2 (wings): capture で使う LLM provider 名。現状は "mock" のみ実装済。
    # 実 provider (openai / anthropic) は別 plan で対応。
    capture_llm_provider: str = "mock"
    capture_llm_model: str | None = None  # 将来用（モデル ID 指定）
    # Git release tag と作業 MD の対応追跡。mode=None は未設定、disabled は明示的な無効化。
    release_tracking: ReleaseTrackingConfig = field(default_factory=ReleaseTrackingConfig)
    release_tracking_base: ReleaseTrackingConfig | None = field(default=None, repr=False)
    # ``flat`` は従来の archive/<filename>、``release`` は release bucket 配下。
    archive_partition: str = "flat"
    archive_partition_base: str | None = field(default=None, repr=False)
    # ``flat`` は queue 内のサブフォルダを捨てて archive 直下へ、``mirror`` は
    # queue 内の相対フォルダを archive 側でも保つ（app-a/plan_x.md → archive/app-a/plan_x.md）。
    archive_layout: str = "flat"
    archive_layout_base: str | None = field(default=None, repr=False)
    # archive へ移すときに参照を直す範囲と誤爆防止（``archive_refs:``）。global の生の値で、
    # project の値とのキー単位の重ね合わせは ``archive_guard.archive_ref_settings`` が行う。
    archive_refs_base: object = field(default_factory=dict, repr=False)
    # AI execution provenance。既定は opt-in で、個人の global config から有効化する。
    # manager=repo はリポ固有台帳・validator を正典にする明示的な委譲モード。
    provenance_enabled: bool = False
    provenance_manager: str = "disabled"
    provenance_ledger: Path = field(
        default_factory=lambda: GLOBAL_CONFIG_PATH.parent / "provenance" / "ai-executions.csv"
    )
    provenance_project_id: str | None = None
    provenance_actor_key: str | None = None
    provenance_delegate_skill: str | None = None
    # 由来トレース用（どのファイルから来たか）。
    sources: list[Path] = field(default_factory=list)
    # config 層の解決結果を write/archive 側が再利用するためのメタデータ。
    project_dir: Path | None = None
    # CLI の ``--project-dir`` で名指しされたフォルダ。設定すると、走査・移送・undo はこの中の
    # 文書だけを対象にする（``project_dir`` は設定を読む場所で、対象は絞らない）。
    only_project: Path | None = None
    archive_dir_explicit: bool = False
    # archive_dir が利用者自身の global config（~/.docsweep/config.yaml）に書かれていたか。
    # project の .docsweep.yaml は clone した他人のものでありうるので、絶対パスや repo の外を
    # 指す archive 先を許すのは global に書かれていたときだけにする。
    archive_dir_from_global: bool = False
    # types: が project の .docsweep.yaml から来たか（その types[].archive_dir も project の中に限る）。
    types_from_project: bool = False
    # 作業 queue を symlink で外へ出すときに信じる行き先。利用者自身の global config
    # （~/.docsweep/config.yaml）の ``trusted_queue_dirs`` だけから読む（project の値は読まない）。
    trusted_queue_dirs: list[Path] = field(default_factory=list)
    # 利用者自身が決めた work_dir（global config の値、無ければ既定）。project の .docsweep.yaml の
    # work_dir は入らない。None なら ``work_dir`` を使う（Config を直接組み立てた呼び出し側）。
    work_dir_base: str | None = None
    archive_partition_explicit: bool = False
    release_tracking_explicit: bool = False
    work_dir_explicit: bool = False
    work_policy_explicit: bool = False
    loaded_from_config: bool = False

    def document_lang(self) -> str:
        """文書へ書き込む言語（``docsweep new`` のテンプレート・状態ラベル・注入文）。

        project / global の ``lang`` を明示していればその値、無ければ表示言語
        （``--lang`` / ``DOCSWEEP_LANG`` / OS）。複数人のリポジトリは ``.docsweep.yaml`` の
        ``lang`` で固定すれば、各自の表示言語に関係なく同じ言語の文書になる。
        """
        from .i18n import SUPPORTED_LANGS, current_lang

        if self.lang_explicit and self.lang in SUPPORTED_LANGS:
            return self.lang
        return current_lang()

    def type_by_name(self, name: str) -> TypeDef | None:
        return next((t for t in self.types if t.name == name), None)

    def match_type(self, filename: str) -> TypeDef | None:
        """ファイル名から type を判定（最初にマッチした定義）。"""
        from fnmatch import fnmatch

        for type_def in self.types:
            if fnmatch(filename, type_def.pattern):
                return type_def
        return None


class ConfigError(ValueError):
    """設定ファイルか、設定を選ぶ引数の誤り（CLI は文面だけを出して終了コード 2 で止める）。"""


def _load_yaml(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except yaml.YAMLError as exc:
        # YAML の構文エラーはここで一番よく止まる。素の PyYAML 例外だと
        # 「どのファイルの話か」も「何を読めばいいか」も分からないので付ける
        # （UX W4 / P71）。壊れた設定を既定へフォールバックさせないのは従来どおり。
        from .doc_links import doc_hint

        hint = doc_hint("config.yaml_parse") or ""
        message = t("config.yaml_unreadable", path=path, error=exc)
        raise ConfigError("\n".join(x for x in (message, hint) if x)) from exc
    if not isinstance(data, dict):
        from .doc_links import doc_hint

        hint = doc_hint("config.yaml_parse") or ""
        message = t("config.yaml_not_mapping", path=path)
        raise ConfigError("\n".join(x for x in (message, hint) if x))
    return data


def project_archive_dir(project_dir: Path) -> str | None:
    """プロジェクト直下の .docsweep.yaml から archive_dir だけを読む（無ければ None）。

    sweep / promote は複数プロジェクトを横断するため、起動時に読んだ単一 config では
    各プロジェクトの archive 先の意図を反映できない。移送直前に対象プロジェクト自身の
    設定を参照するための軽量フック（roots 等の他キーはここでは解決しない）。
    壊れた YAML は黙って既定へフォールバックせず例外を伝播させる
    （意図しない場所へのファイル移送を防ぐ）。
    """
    cfg = _load_yaml(project_dir / PROJECT_CONFIG_NAME)
    v = cfg.get("archive_dir")
    return str(v) if v else None


@dataclass(frozen=True)
class ArchiveRoute:
    """archive 先と、それがどう決まったか。

    ``sweep --dry-run --json`` が移送先だけでなく **選択根拠** を返せるようにするための型。
    根拠が見えないと、意図しない移送先を dry-run の段階で判断できない。
    """

    archive_dir: str
    source: str
    """``explicit_project`` / ``explicit_global`` / ``private_queue`` / ``shared_root``。"""

    legacy_root: str | None = None
    """既存の repo 直下 archive があり、今後そこへは移送しない場合にその相対パス。"""


def archive_route_for_project(project_dir: Path, config: Config) -> ArchiveRoute:
    """archive 先とその選択根拠を決める。

    優先順位は次のとおり。

    1. project の ``archive_dir`` 明示
    2. global の ``archive_dir`` 明示
    3. ``work_policy: private``（既定）のとき ``<work_dir>/archive``
    4. ``work_policy: shared`` のとき互換の repo 直下 ``archive``

    3 は 2026-08-29 に条件を広げた。以前は ``work_dir`` / ``work_policy`` のいずれかを
    **明示していた場合だけ** queue 内へ連動させ、設定を書いていない project は repo 直下
    ``archive/`` を使っていた。しかし既定値は ``work_dir=docs/local`` /
    ``work_policy=private`` / ``archive_dir=archive`` なので、**設定を書いていない project は
    private な作業文書を git 追跡され得る場所へ既定で移送していた**。「private queue の文書を
    Git 追跡され得る場所へ無警告で移さない」という不変条件を、既定のまま満たしていない。

    既に repo 直下 ``archive/`` を運用している project は移送先が変わるため、
    ``legacy_root`` にその場所を入れて呼び出し側から警告できるようにする（黙って変えない）。
    """
    project_path = Path(project_dir)
    project_cfg = _load_yaml(project_path / PROJECT_CONFIG_NAME)
    explicit = project_cfg.get("archive_dir")
    if explicit:
        return ArchiveRoute(str(explicit), "explicit_project")
    if config.archive_dir_explicit:
        return ArchiveRoute(config.archive_dir, "explicit_global")
    work_dir, work_policy, _secret_policy = project_work_settings(project_path, config)
    if work_policy != "private":
        return ArchiveRoute(config.archive_dir, "shared_root")
    archive_root = work_dir.rstrip("/").rstrip("\\")
    resolved = f"{archive_root}/archive"
    legacy = config.archive_dir
    legacy_path = project_path / legacy
    has_legacy = False
    if resolved != legacy:
        try:
            has_legacy = legacy_path.is_dir() and any(legacy_path.iterdir())
        except OSError:
            has_legacy = False
    return ArchiveRoute(resolved, "private_queue", legacy if has_legacy else None)


def archive_dir_for_project(project_dir: Path, config: Config) -> str:
    """archive 先を決める（互換 API）。根拠も要るなら :func:`archive_route_for_project`。"""
    return archive_route_for_project(project_dir, config).archive_dir


def resolve_work_dir(project_dir: Path, work_dir: str | None = None) -> Path:
    """プロジェクト相対の作業 queue を絶対パスへ解決する。

    ``work_dir`` は意図しないプロジェクト外書き込みを防ぐため、絶対パスと ``..`` に
    よる脱出を受け付けない。ここではディレクトリを作成しない。
    """
    root = Path(os.path.abspath(os.path.normpath(os.fspath(project_dir))))
    raw = str(work_dir or DEFAULT_WORK_DIR).strip() or DEFAULT_WORK_DIR
    candidate = Path(os.path.expanduser(raw))
    # ``C:relative`` is not absolute according to pathlib on Windows, but it is
    # drive-qualified and would be resolved against the process drive rather
    # than the project. Treat all Windows drive/UNC forms as invalid here.
    windows_candidate = PureWindowsPath(raw)
    if candidate.is_absolute() or windows_candidate.is_absolute() or windows_candidate.drive:
        raise ConfigError(t("config.work_dir_not_relative"))
    target = Path(os.path.abspath(os.path.normpath(os.fspath(root / candidate))))
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ConfigError(t("config.work_dir_outside_project")) from exc
    return target


def relative_work_dir(project_dir: Path, work_dir: str | None = None) -> str:
    """inject / UI 表示用に、解決済み queue を POSIX 相対表記で返す。"""
    root = Path(os.path.abspath(os.path.normpath(os.fspath(project_dir))))
    return resolve_work_dir(root, work_dir).relative_to(root).as_posix()


def project_work_settings(project_dir: Path, config: Config) -> tuple[str, str, str]:
    """プロジェクト設定の work/secret 3 値だけを軽量に解決する。"""
    raw = _load_yaml(Path(project_dir) / PROJECT_CONFIG_NAME)
    work_dir = str(raw.get("work_dir") or config.work_dir or DEFAULT_WORK_DIR).strip()
    raw_work_policy = str(raw.get("work_policy") or config.work_policy or "private").strip().lower()
    raw_secret_policy = str(raw.get("secret_policy") or config.secret_policy or "block").strip().lower()
    return (
        work_dir or DEFAULT_WORK_DIR,
        raw_work_policy if raw_work_policy in WORK_POLICIES else "private",
        raw_secret_policy if raw_secret_policy in SECRET_POLICIES else "block",
    )


def release_tracking_for_project(
    config: Config, project_dir: Path
) -> ReleaseTrackingConfig:
    """Resolve release tracking for a project in a cross-project operation."""
    project_path = Path(project_dir)
    if (
        config.project_dir is not None
        and Path(config.project_dir).resolve() == project_path.resolve()
    ):
        return config.release_tracking
    base = config.release_tracking_base or config.release_tracking
    project_cfg = _load_yaml(project_path / PROJECT_CONFIG_NAME)
    layer = _release_tracking_layer(
        project_cfg.get("release_tracking"),
        source=project_path / PROJECT_CONFIG_NAME,
        from_project=True,
    )
    return _resolve_release_tracking(base, layer)


def archive_partition_for_project(config: Config, project_dir: Path) -> str:
    """Resolve ``archive_partition`` for a project in a cross-project operation."""
    project_path = Path(project_dir)
    if (
        config.project_dir is not None
        and Path(config.project_dir).resolve() == project_path.resolve()
    ):
        return config.archive_partition
    project_cfg = _load_yaml(project_path / PROJECT_CONFIG_NAME)
    project_value = _archive_partition_value(
        project_cfg.get("archive_partition"), source=project_path / PROJECT_CONFIG_NAME
    )
    return project_value or config.archive_partition_base or config.archive_partition


def archive_layout_for_project(config: Config, project_dir: Path) -> str:
    """Resolve ``archive_layout`` for a project in a cross-project operation."""
    project_path = Path(project_dir)
    if (
        config.project_dir is not None
        and Path(config.project_dir).resolve() == project_path.resolve()
    ):
        return config.archive_layout
    project_cfg = _load_yaml(project_path / PROJECT_CONFIG_NAME)
    project_value = _archive_layout_value(
        project_cfg.get("archive_layout"), source=project_path / PROJECT_CONFIG_NAME
    )
    return project_value or config.archive_layout_base or config.archive_layout


def config_for_project(config: Config, project_dir: Path) -> Config:
    """横断処理で選ばれた project の queue 設定を Config に反映する。"""
    work_dir, work_policy, secret_policy = project_work_settings(project_dir, config)
    project_cfg = _load_yaml(Path(project_dir) / PROJECT_CONFIG_NAME)
    project_template_sections = _parse_template_sections(
        project_cfg.get("template_sections"),
        source=Path(project_dir) / PROJECT_CONFIG_NAME,
    )
    same_project = (
        config.project_dir is not None
        and Path(config.project_dir).resolve() == Path(project_dir).resolve()
    )
    template_base = (
        config.template_sections
        if same_project or config.template_sections_base is None
        else config.template_sections_base
    )
    return replace(
        config,
        work_dir=work_dir,
        work_policy=work_policy,
        secret_policy=secret_policy,
        template_sections=_merge_template_sections(
            template_base, project_template_sections
        ),
        release_tracking=release_tracking_for_project(config, project_dir),
        archive_partition=archive_partition_for_project(config, project_dir),
        archive_layout=archive_layout_for_project(config, project_dir),
        project_dir=Path(project_dir).resolve(),
        work_dir_base=(
            config.work_dir_base if config.work_dir_base is not None else config.work_dir
        ),
        work_dir_explicit=(config.work_dir_explicit or "work_dir" in project_cfg),
        work_policy_explicit=(config.work_policy_explicit or "work_policy" in project_cfg),
    )


def privacy_enforced(config: Config) -> bool:
    """private queue を保存前に強制する設定が明示されているか。"""
    # load_config の空設定は旧利用者との互換 fallback として警告運用にする。
    # 直接 Config を組み立てる service/API 利用者は明示的な安全既定を受ける。
    return bool(
        config.work_dir_explicit
        or config.work_policy_explicit
        or not config.loaded_from_config
    )


def _parse_types(raw: list | None) -> list[TypeDef] | None:
    if not raw:
        return None
    out: list[TypeDef] = []
    for r in raw:
        out.append(
            TypeDef(
                name=r["name"],
                pattern=r["pattern"],
                sections=tuple(r.get("sections") or ()),
                summary_section=r.get("summary_section") or _canonical_heading("summary"),
                stale_days=int(r.get("stale_days", 90)),
                archive_dir=r.get("archive_dir"),
            )
        )
    return out


def _parse_template_sections(
    raw: object, *, source: Path | None = None
) -> dict[str, tuple[TemplateSection, ...]]:
    """``template_sections`` の設定を検証済みの内部表現へ変換する。"""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ConfigError(_template_sections_error(source, t("config.must_be_mapping")))

    parsed: dict[str, tuple[TemplateSection, ...]] = {}
    for raw_type, raw_sections in raw.items():
        if not isinstance(raw_type, str) or raw_type not in DEFAULT_TEMPLATE_SECTION_HEADINGS:
            allowed = ", ".join(sorted(DEFAULT_TEMPLATE_SECTION_HEADINGS))
            raise ConfigError(
                _template_sections_error(
                    source,
                    t("config.template_sections_type_invalid", allowed=allowed, value=raw_type),
                )
            )
        if raw_sections is None:
            parsed[raw_type] = ()
            continue
        if not isinstance(raw_sections, list):
            raise ConfigError(
                _template_sections_error(
                    source, t("config.template_sections_not_list", doc_type=raw_type)
                )
            )

        sections: list[TemplateSection] = []
        seen: set[str] = set()
        reserved = DEFAULT_TEMPLATE_SECTION_HEADINGS[raw_type]
        for index, raw_section in enumerate(raw_sections, start=1):
            if not isinstance(raw_section, Mapping):
                raise ConfigError(
                    _template_sections_error(
                        source,
                        t("config.template_section_not_mapping", doc_type=raw_type, index=index),
                    )
                )
            heading = raw_section.get("heading")
            body = raw_section.get("body")
            if not isinstance(heading, str) or not heading.strip():
                raise ConfigError(
                    _template_sections_error(
                        source,
                        t("config.template_section_heading_empty", doc_type=raw_type, index=index),
                    )
                )
            if not isinstance(body, str) or not body.strip():
                raise ConfigError(
                    _template_sections_error(
                        source,
                        t("config.template_section_body_empty", doc_type=raw_type, index=index),
                    )
                )
            heading = heading.strip()
            if "\n" in heading or "\r" in heading or heading.startswith("#"):
                raise ConfigError(
                    _template_sections_error(
                        source,
                        t("config.template_section_heading_markdown", doc_type=raw_type, index=index),
                    )
                )
            if heading in reserved:
                raise ConfigError(
                    _template_sections_error(
                        source,
                        t(
                            "config.template_section_heading_reserved",
                            doc_type=raw_type,
                            index=index,
                            heading=heading,
                        ),
                    )
                )
            if heading in seen:
                raise ConfigError(
                    _template_sections_error(
                        source,
                        t("config.template_section_heading_duplicate", doc_type=raw_type, heading=heading),
                    )
                )
            seen.add(heading)
            sections.append(TemplateSection(heading=heading, body=body.strip()))
        parsed[raw_type] = tuple(sections)
    return parsed


def _template_sections_error(source: Path | None, message: str) -> str:
    prefix = f"{source}: " if source is not None else "template_sections: "
    return prefix + message


def _merge_template_sections(
    base: Mapping[str, tuple[TemplateSection, ...]],
    override: Mapping[str, tuple[TemplateSection, ...]],
) -> dict[str, tuple[TemplateSection, ...]]:
    """global を基底に project を重ね、同じ見出しは project で置換する。"""
    merged: dict[str, list[TemplateSection]] = {
        doc_type: list(sections) for doc_type, sections in base.items()
    }
    for doc_type, sections in override.items():
        if not sections:
            merged[doc_type] = []
            continue
        current = merged.setdefault(doc_type, [])
        positions = {section.heading: index for index, section in enumerate(current)}
        for section in sections:
            position = positions.get(section.heading)
            if position is None:
                positions[section.heading] = len(current)
                current.append(section)
            else:
                current[position] = section
    return {doc_type: tuple(sections) for doc_type, sections in merged.items()}


def _merge(base: dict, override: dict) -> dict:
    """浅いマージ（部分上書き）。値が None のキーは無視して base を継承する。"""
    out = dict(base)
    for k, v in override.items():
        if v is None:
            continue
        out[k] = v
    return out


def _project_ledger_allowed(ledger: Path, project_base: Path, global_base: Path) -> bool:
    """project の層が指す provenance 台帳を採ってよいか（.csv で、project か global の中）。"""
    if ledger.suffix.lower() != ".csv":
        return False
    try:
        real = ledger.resolve()
        bases = [project_base.resolve(), global_base.resolve()]
    except (OSError, RuntimeError):
        return False
    return any(real == base or real.is_relative_to(base) for base in bases)


def _safe_bool(value: object, default: bool) -> bool:
    """設定値の bool を安全に読む（未知の表記は既定値へ戻す）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "yes", "1", "on"}:
            return True
        if normalized in {"false", "no", "0", "off"}:
            return False
    return default


RELEASE_TAG_PATTERN_PRESETS = frozenset({"semver", "semver_no_v", "semver_optional_v"})


def _release_tracking_layer(
    raw: object, *, source: Path | None = None, from_project: bool = False
) -> dict[str, object]:
    """Parse one ``release_tracking`` YAML layer without applying inheritance.

    ``from_project`` の層（project の ``.docsweep.yaml``。clone した他人のものでありうる）の
    ``tag_pattern`` はプリセット名だけを受ける。任意の正規表現は照合に時間がかかる形を
    書けるので、利用者自身の global config からだけ受ける。
    """
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        prefix = f"{source}: " if source is not None else "release_tracking: "
        raise ConfigError(prefix + t("config.must_be_mapping"))

    parsed: dict[str, object] = {}
    if "mode" in raw and raw.get("mode") is not None:
        mode = str(raw.get("mode")).strip().lower()
        if mode not in RELEASE_TRACKING_MODES:
            raise ConfigError(
                t(
                    "config.release_tracking_mode_invalid",
                    source=source or "release_tracking",
                    value=mode,
                )
            )
        parsed["mode"] = mode

    if "tag_pattern" in raw and raw.get("tag_pattern") is not None:
        pattern = str(raw.get("tag_pattern")).strip()
        if not pattern:
            raise ConfigError(
                t("config.release_tracking_tag_pattern_empty", source=source or "release_tracking")
            )
        if from_project and pattern.lower() not in RELEASE_TAG_PATTERN_PRESETS:
            raise ConfigError(
                t(
                    "config.release_tracking_tag_pattern_project_custom",
                    source=source or "release_tracking",
                    allowed=", ".join(sorted(RELEASE_TAG_PATTERN_PRESETS)),
                )
            )
        parsed["tag_pattern"] = pattern

    if "archive_group_by" in raw and raw.get("archive_group_by") is not None:
        grouping = str(raw.get("archive_group_by")).strip().lower()
        if grouping not in RELEASE_ARCHIVE_GROUPS:
            raise ConfigError(
                t(
                    "config.release_tracking_group_invalid",
                    source=source or "release_tracking",
                    allowed=", ".join(sorted(RELEASE_ARCHIVE_GROUPS)),
                    value=grouping,
                )
            )
        parsed["archive_group_by"] = grouping

    if "default_target" in raw and raw.get("default_target") is not None:
        target = str(raw.get("default_target")).strip()
        parsed["default_target"] = target or None

    if "include_prerelease" in raw:
        parsed["include_prerelease"] = _safe_bool(raw.get("include_prerelease"), False)

    if "tag_prefix" in raw and raw.get("tag_prefix") is not None:
        prefix = str(raw.get("tag_prefix")).strip().lower()
        aliases = {"": "none", "none": "none", "no": "none", "v": "v", "optional": "optional", "either": "optional", "any": "optional"}
        normalized = aliases.get(prefix)
        if normalized is None:
            raise ConfigError(
                t(
                    "config.release_tracking_tag_prefix_invalid",
                    source=source or "release_tracking",
                    value=prefix,
                )
            )
        parsed["tag_prefix"] = normalized
    elif "allow_v_prefix" in raw:
        parsed["tag_prefix"] = "optional" if _safe_bool(raw.get("allow_v_prefix"), False) else "none"

    return parsed


def _resolve_release_tracking(
    base: ReleaseTrackingConfig,
    override: Mapping[str, object] | None = None,
) -> ReleaseTrackingConfig:
    """Apply a parsed project layer over a global/effective base."""
    values: dict[str, object] = {
        "mode": base.mode,
        "tag_pattern": base.tag_pattern,
        "archive_group_by": base.archive_group_by,
        "default_target": base.default_target,
        "include_prerelease": base.include_prerelease,
        "tag_prefix": base.tag_prefix,
    }
    if override:
        values.update(override)
    return ReleaseTrackingConfig(
        mode=cast(str | None, values["mode"]),
        tag_pattern=cast(str, values["tag_pattern"]),
        archive_group_by=cast(str, values["archive_group_by"]),
        default_target=cast(str | None, values["default_target"]),
        include_prerelease=cast(bool, values["include_prerelease"]),
        tag_prefix=cast(str, values["tag_prefix"]),
    )


def _archive_partition_value(raw: object, *, source: Path | None = None) -> str | None:
    """Read the top-level ``archive_partition`` setting."""
    if raw is None:
        return None
    value = str(raw).strip().lower()
    if value == "none":
        value = "flat"
    if value not in ARCHIVE_PARTITIONS:
        raise ConfigError(
            t("config.archive_partition_invalid", source=source or "archive_partition", value=value)
        )
    return value


def _archive_layout_value(raw: object, *, source: Path | None = None) -> str | None:
    """Read the top-level ``archive_layout`` setting."""
    if raw is None:
        return None
    value = str(raw).strip().lower()
    if value not in ARCHIVE_LAYOUTS:
        raise ConfigError(
            t("config.archive_layout_invalid", source=source or "archive_layout", value=value)
        )
    return value


def _resolve_roots(values: list[str] | None, base_dir: Path) -> list[Path]:
    roots: list[Path] = []
    for v in values or []:
        p = Path(os.path.expanduser(str(v)))
        if not p.is_absolute():
            p = (base_dir / p).resolve()
        roots.append(p)
    return roots


def _global_trusted_queue_dirs(raw: object, base_dir: Path) -> list[Path]:
    """global config の ``trusted_queue_dirs``（文字列 1 つか文字列の並び）を絶対パスにする。"""
    if raw is None:
        return []
    values = [raw] if isinstance(raw, str) else raw
    if not isinstance(values, (list, tuple)):
        return []
    return _resolve_roots([str(v) for v in values if isinstance(v, str) and v.strip()], base_dir)


def load_config(
    *,
    project_dir: Path | None = None,
    explicit_roots: list[str] | None = None,
    profile: str | None = None,
    global_path: Path | None = None,
) -> Config:
    """3 層をマージして Config を返す。

    explicit_roots（位置引数）が来たら config 不要の単発スキャンとして最優先で使う。
    """
    global_path = global_path or GLOBAL_CONFIG_PATH
    sources: list[Path] = []

    g = _load_yaml(global_path)
    if g:
        sources.append(global_path)

    project_cfg: dict = {}
    project_config_path: Path | None = None
    if project_dir is not None:
        project_config_path = project_dir / PROJECT_CONFIG_NAME
        project_cfg = _load_yaml(project_config_path)
        if project_cfg:
            sources.append(project_config_path)

    merged = _merge(g, project_cfg)

    # ``release_tracking`` is a nested, tri-state setting.  A shallow merge would
    # discard global defaults when a project only overrides one key and would
    # make an explicit project ``disabled`` indistinguishable from omission.
    global_release_tracking = _resolve_release_tracking(
        ReleaseTrackingConfig(),
        _release_tracking_layer(g.get("release_tracking"), source=global_path),
    )
    project_release_layer = _release_tracking_layer(
        project_cfg.get("release_tracking"), source=project_config_path, from_project=True
    )
    release_tracking = _resolve_release_tracking(
        global_release_tracking, project_release_layer
    )
    global_partition = _archive_partition_value(
        g.get("archive_partition"), source=global_path
    )
    project_partition = _archive_partition_value(
        project_cfg.get("archive_partition"), source=project_config_path
    )
    archive_partition = project_partition or global_partition or "flat"
    global_layout = _archive_layout_value(g.get("archive_layout"), source=global_path)
    project_layout = _archive_layout_value(
        project_cfg.get("archive_layout"), source=project_config_path
    )
    archive_layout = project_layout or global_layout or "flat"

    raw_work_dir = merged.get("work_dir") or DEFAULT_WORK_DIR
    work_dir = str(raw_work_dir).strip() or DEFAULT_WORK_DIR
    raw_work_policy = str(merged.get("work_policy") or "private").strip().lower()
    work_policy = raw_work_policy if raw_work_policy in WORK_POLICIES else "private"
    raw_secret_policy = str(merged.get("secret_policy") or "block").strip().lower()
    secret_policy = raw_secret_policy if raw_secret_policy in SECRET_POLICIES else "block"

    # roots の決定（優先順位: 位置引数 > profile > roots）。
    # 相対パスは「それを定義した config のあるディレクトリ」基準で解決する。プロジェクト
    # .docsweep.yaml の相対値は project_dir、グローバルの相対値は ~/.docsweep/ 基準。
    base_dir = project_dir or Path.cwd()
    g_profiles = g.get("profiles") or {}
    p_profiles = project_cfg.get("profiles") or {}
    if explicit_roots:
        roots = _resolve_roots(explicit_roots, base_dir)
    elif profile:
        if profile in p_profiles:
            roots = _resolve_roots(p_profiles[profile], base_dir)
        elif profile in g_profiles:
            roots = _resolve_roots(g_profiles[profile], global_path.parent)
        else:
            raise ConfigError(t("config.profile_not_found", profile=profile))
    elif project_cfg.get("roots"):
        roots = _resolve_roots(project_cfg.get("roots"), base_dir)
    else:
        roots = _resolve_roots(g.get("roots"), global_path.parent)

    profiles_resolved = {
        name: _resolve_roots(vals, global_path.parent) for name, vals in g_profiles.items()
    }
    profiles_resolved.update(
        {name: _resolve_roots(vals, base_dir) for name, vals in p_profiles.items()}
    )

    types = _parse_types(merged.get("types")) or list(DEFAULT_TYPES)
    global_template_sections = _parse_template_sections(
        g.get("template_sections"), source=global_path
    )
    project_template_sections = _parse_template_sections(
        project_cfg.get("template_sections"), source=project_config_path
    )
    template_sections = _merge_template_sections(
        global_template_sections, project_template_sections
    )
    state_model = build_state_model(merged.get("states"))

    # ``due:`` ブロックは shallow merge ではなくキー単位の deep merge で重ねる。
    # 優先順位: プロジェクト > グローバル > 内蔵 DEFAULT。
    # 例: グローバルで plan=7、プロジェクトで pending=3 だけ設定したい時、
    # 両者の値が共存し片方が片方を巻き添えで消さない（「プロジェクトの方が強い」を
    # 「プロジェクトが書いたキーだけ強い」として正確に表現する）。
    g_due = g.get("due") or {}
    p_due = project_cfg.get("due") or {}
    # 直下の default_offset_days / stale_thresholds が try/except で保護しているのと同じく、
    # ユーザー YAML に文字列や None が入っても load_config を落とさない。落とすと
    # doctor / brief / scan など全コマンドが起動不能になる。
    def _safe_int(value: object, default: int) -> int:
        # bool は int の派生なので先に弾く（true が 1 として通ると設定ミスが黙って通る）。
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return default
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    due_warn = _safe_int(
        p_due.get("postpone_warn_threshold", g_due.get("postpone_warn_threshold", 3)),
        3,
    )
    due_alert = _safe_int(
        p_due.get("postpone_alert_threshold", g_due.get("postpone_alert_threshold", 5)),
        5,
    )
    offsets: dict[str, int] = dict(DEFAULT_DUE_OFFSET_DAYS)
    for layer in (g_due.get("default_offset_days"), p_due.get("default_offset_days")):
        if isinstance(layer, dict):
            for k, v in layer.items():
                try:
                    offsets[str(k)] = int(v)
                except (TypeError, ValueError):
                    # 不正な値は前段（global → DEFAULT）の値を温存（嘘の日付を量産しない方針）。
                    pass

    # UX W4 / P20: 習慣メトリクスの表示可否（project > global > 既定 true）。
    metrics_raw = project_cfg.get("metrics", g.get("metrics", True))
    metrics_enabled_value = False if metrics_raw is False else True

    # UX W4 / P59: 一括破壊操作の 2 段階確認しきい値（project > global > 既定 20）。
    bulk_confirm_threshold = _safe_int(
        project_cfg.get("bulk_confirm_threshold", g.get("bulk_confirm_threshold", 20)),
        20,
    )

    # C2: `known_tags` / `stale_thresholds` も deep merge（project 上書き優先）。
    known_tags_set: list[str] = []
    for layer in (g.get("known_tags"), project_cfg.get("known_tags")):
        if isinstance(layer, list):
            for tag in layer:
                s = str(tag).strip()
                if s and s not in known_tags_set:
                    known_tags_set.append(s)

    stale_thresholds: dict[str, int] = dict(DEFAULT_STALE_THRESHOLDS)
    for layer in (g.get("stale_thresholds"), project_cfg.get("stale_thresholds")):
        if isinstance(layer, dict):
            for k, v in layer.items():
                try:
                    stale_thresholds[str(k)] = int(v)
                except (TypeError, ValueError):
                    pass

    # C1 (wings): ``projects:`` ブロックは ~/.docsweep/config.yaml の所属。
    # ``search_paths`` (グロブ文字列のリスト) と ``exclude`` (除外グロブ) を読み込む。
    # プロジェクト側で上書きするケースは稀（プロジェクト自身が含まれてしまうため）だが
    # 一応 deep merge する（project が強い）。
    g_proj = g.get("projects") or {}
    p_proj = project_cfg.get("projects") or {}
    search_paths: list[str] = []
    for layer in (g_proj.get("search_paths"), p_proj.get("search_paths")):
        if isinstance(layer, list):
            search_paths = [str(p) for p in layer if p]
    # exclude は積み重ね（DEFAULT に追記する形）。明示空配列が来たらクリアする。
    search_exclude: list[str] = list(DEFAULT_SEARCH_EXCLUDE)
    for layer in (g_proj.get("exclude"), p_proj.get("exclude")):
        if isinstance(layer, list):
            for pat in layer:
                s = str(pat).strip()
                if s and s not in search_exclude:
                    search_exclude.append(s)

    # workspace は release tracking の一括棚卸し専用。roots/search_paths と混同しないよう
    # 明示された値だけを保持し、設定なしでは一括走査の対象を暗黙に広げない。
    g_workspace = g.get("workspace") or {}
    p_workspace = project_cfg.get("workspace") or {}
    workspace_roots: list[str] = []
    workspace_exclude: list[str] = []
    for layer, layer_base in (
        (g_workspace, global_path.parent),
        (p_workspace, project_dir or Path.cwd()),
    ):
        if not isinstance(layer, dict):
            continue
        if isinstance(layer.get("roots"), list):
            workspace_roots = [
                str(path)
                for path in _resolve_roots(
                    [str(value) for value in layer["roots"] if value],
                    layer_base,
                )
            ]
        if isinstance(layer.get("exclude"), list):
            for value in layer["exclude"]:
                pattern = str(value).strip()
                if pattern and pattern not in workspace_exclude:
                    workspace_exclude.append(pattern)

    # C2 (wings): ``llm:`` ブロックで capture の LLM provider を指定する。
    # 例: llm: { provider: mock, model: null }。実 provider 追加は別 plan で対応。
    g_llm = g.get("llm") or {}
    p_llm = project_cfg.get("llm") or {}
    capture_llm_provider = "mock"
    capture_llm_model: str | None = None
    for layer in (g_llm, p_llm):
        if not isinstance(layer, dict):
            continue
        if layer.get("provider"):
            capture_llm_provider = str(layer["provider"]).strip() or "mock"
        if layer.get("model"):
            capture_llm_model = str(layer["model"]).strip() or None

    # C2: ``user:`` ブロックは ~/.docsweep/config.yaml にだけ書く想定だが、プロジェクト側で
    # 上書きしたいケースも想定して両方マージする（project が強い）。
    g_user = g.get("user") or {}
    p_user = project_cfg.get("user") or {}
    user_name = None
    user_email = None
    for layer in (g_user, p_user):
        if not isinstance(layer, dict):
            continue
        if layer.get("name"):
            user_name = str(layer["name"]).strip() or None
        if layer.get("email"):
            user_email = str(layer["email"]).strip() or None

    # AI provenance は global で opt-in し、project が manager / ledger 等を部分上書きする。
    # ledger の相対パスは、値を書いた config ファイルのディレクトリを基準に解決する。
    provenance_enabled = False
    provenance_manager = "disabled"
    provenance_ledger = global_path.parent / "provenance" / "ai-executions.csv"
    provenance_project_id: str | None = None
    provenance_actor_key: str | None = None
    provenance_delegate_skill: str | None = None

    # project の .docsweep.yaml は clone した他人のものでありうる。project の層では
    # 有効にすること・manager: docsweep にすることはできず（無効化と manager: repo への委譲だけ）、
    # 台帳は project か global config のフォルダの中の .csv だけを指せる。
    for layer, layer_base, from_global in (
        (g.get("provenance") or {}, global_path.parent, True),
        (project_cfg.get("provenance") or {}, project_dir or Path.cwd(), False),
    ):
        if not isinstance(layer, dict):
            continue
        if "enabled" in layer:
            enabled_value = _safe_bool(layer.get("enabled"), provenance_enabled)
            if from_global or not enabled_value:
                provenance_enabled = enabled_value
        if layer.get("manager"):
            candidate = str(layer["manager"]).strip().lower()
            if candidate in PROVENANCE_MANAGERS and (from_global or candidate != "docsweep"):
                provenance_manager = candidate
        if layer.get("ledger"):
            candidate_path = Path(os.path.expanduser(str(layer["ledger"])))
            ledger_path = (
                candidate_path if candidate_path.is_absolute()
                else (Path(layer_base) / candidate_path).resolve()
            )
            if from_global or _project_ledger_allowed(
                ledger_path, Path(layer_base), global_path.parent
            ):
                provenance_ledger = ledger_path
        if "project_id" in layer:
            provenance_project_id = str(layer.get("project_id") or "").strip() or None
        if "actor_key" in layer:
            provenance_actor_key = str(layer.get("actor_key") or "").strip() or None
        if "delegate_skill" in layer:
            provenance_delegate_skill = str(layer.get("delegate_skill") or "").strip() or None
    if provenance_manager == "disabled":
        provenance_enabled = False

    return Config(
        roots=roots,
        profiles=profiles_resolved,
        archive_dir=merged.get("archive_dir") or "archive",
        work_dir=work_dir,
        work_policy=work_policy,
        secret_policy=secret_policy,
        ignore=list(merged.get("ignore") or []),
        use_gitignore=bool(merged.get("use_gitignore", True)),
        types=types,
        template_sections=template_sections,
        template_sections_base=global_template_sections,
        state_model=state_model,
        project_markers=list(merged.get("project_markers") or DEFAULT_PROJECT_MARKERS),
        lang=merged.get("lang") or None,
        due_warn_threshold=due_warn,
        due_alert_threshold=due_alert,
        due_default_offset_days=offsets,
        metrics_enabled=metrics_enabled_value,
        bulk_confirm_threshold=bulk_confirm_threshold,
        known_tags=known_tags_set,
        stale_thresholds=stale_thresholds,
        user_name=user_name,
        user_email=user_email,
        search_paths=search_paths,
        search_exclude=search_exclude,
        workspace_roots=workspace_roots,
        workspace_exclude=workspace_exclude,
        capture_llm_provider=capture_llm_provider,
        capture_llm_model=capture_llm_model,
        release_tracking=release_tracking,
        release_tracking_base=global_release_tracking,
        archive_partition=archive_partition,
        archive_partition_base=global_partition or "flat",
        archive_layout=archive_layout,
        archive_layout_base=global_layout or "flat",
        archive_refs_base=g.get("archive_refs") or {},
        provenance_enabled=provenance_enabled,
        provenance_manager=provenance_manager,
        provenance_ledger=provenance_ledger,
        provenance_project_id=provenance_project_id,
        provenance_actor_key=provenance_actor_key,
        provenance_delegate_skill=provenance_delegate_skill,
        sources=sources,
        project_dir=project_dir.resolve() if project_dir is not None else None,
        archive_dir_explicit=("archive_dir" in g or "archive_dir" in project_cfg),
        archive_dir_from_global=("archive_dir" in g and "archive_dir" not in project_cfg),
        types_from_project=bool(project_cfg.get("types")),
        trusted_queue_dirs=_global_trusted_queue_dirs(g.get("trusted_queue_dirs"), global_path.parent),
        work_dir_base=str(g.get("work_dir") or DEFAULT_WORK_DIR).strip() or DEFAULT_WORK_DIR,
        archive_partition_explicit=("archive_partition" in g or "archive_partition" in project_cfg),
        lang_explicit=bool(g.get("lang") or project_cfg.get("lang")),
        release_tracking_explicit=("release_tracking" in g or "release_tracking" in project_cfg),
        work_dir_explicit=("work_dir" in g or "work_dir" in project_cfg),
        work_policy_explicit=("work_policy" in g or "work_policy" in project_cfg),
        loaded_from_config=True,
    )


# ------------------------------------------------------------------
# C2: `docsweep config` CLI / Web UI 共通の user 設定読み書き
# 保存先は ~/.docsweep/config.yaml。``user:`` ブロックだけを単独で更新し、他のキーは温存する。
# ------------------------------------------------------------------


# `docsweep config` で扱える key の許可リスト（typo 防止）。
# ネスト記法 ``user.name`` / ``user.email`` のフラット表現で受ける。
SETTABLE_KEYS: frozenset[str] = frozenset({"user.name", "user.email"})


def get_user_setting(key: str, *, global_path: Path | None = None) -> str | None:
    """``user.name`` / ``user.email`` を ~/.docsweep/config.yaml から読む。

    プロジェクト側の上書きは load_config 経由で見る（こちらはグローバル単体読み出し用）。
    """
    if key not in SETTABLE_KEYS:
        raise ValueError(t("config.unknown_setting_key", name=key, allowed=sorted(SETTABLE_KEYS)))
    data = _load_yaml(global_path or GLOBAL_CONFIG_PATH)
    section, name = key.split(".", 1)
    sec = data.get(section) if isinstance(data, dict) else None
    if not isinstance(sec, dict):
        return None
    v = sec.get(name)
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def set_user_setting(
    key: str, value: str | None, *, global_path: Path | None = None
) -> Path:
    """``user.name`` / ``user.email`` を ~/.docsweep/config.yaml に書く。

    ``user:`` の行だけを書き換え、ほかのキー・コメント・並びは残す。
    ``value=None`` でキー削除。書き込み先のパスを返す。
    """
    if key not in SETTABLE_KEYS:
        raise ValueError(t("config.unknown_setting_key", name=key, allowed=sorted(SETTABLE_KEYS)))
    path = global_path or GLOBAL_CONFIG_PATH
    from .atomic import write_atomic
    from .workspace_migration import section_after_text

    data = _load_yaml(path)
    text = path.open("r", encoding="utf-8", newline="").read() if path.is_file() else ""
    raw = copy.deepcopy(data)
    section, name = key.split(".", 1)
    sec = data.get(section) if isinstance(data, dict) else None
    if not isinstance(sec, dict):
        sec = {}
    if value is None or value == "":
        sec.pop(name, None)
    else:
        sec[name] = str(value).strip()
    if sec:
        data[section] = sec
    else:
        data.pop(section, None)
    after = section_after_text(text, raw, data, section, {name: sec.get(name)})
    # 設定ファイルが symlink のときは、link を普通のファイルに置き換えず実体のほうを書く。
    write_atomic(path.resolve(), after)
    return path


def list_settings(*, global_path: Path | None = None) -> dict[str, str | None]:
    """``--list`` 用の現在値スナップショット（None = 未設定）。"""
    return {k: get_user_setting(k, global_path=global_path) for k in sorted(SETTABLE_KEYS)}
