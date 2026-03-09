import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


CONFIG_PATH = Path(__file__).resolve().parent / "config.json"
USER_AGENT = "CSA-USB-Downloader/1.0"


def prevent_system_sleep() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        es_continuous = 0x80000000
        es_system_required = 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(es_continuous | es_system_required)
    except Exception:
        pass


def allow_system_sleep() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        es_continuous = 0x80000000
        ctypes.windll.kernel32.SetThreadExecutionState(es_continuous)
    except Exception:
        pass


@dataclass(frozen=True)
class JsonFileItem:
    name: str
    path: str
    download_url: str


@dataclass(frozen=True)
class SoftwareEntry:
    name: str
    description: str
    tags: list[str]
    file_name: str | None
    uri: str | None
    hash_value: str | None
    platform: str | None


def load_config() -> dict[str, Any]:
    with CONFIG_PATH.open("r", encoding="utf-8") as config_file:
        config = json.load(config_file)
    if not isinstance(config, dict):
        raise ValueError("config.json must contain a JSON object.")
    return config


def get_repo_api_lists_url() -> str:
    config = load_config()
    value = config.get("repo_api_lists_url")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("config.json must define a non-empty string: repo_api_lists_url")
    return value.strip()


def http_get_json(url: str) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read()
    return json.loads(data.decode("utf-8"))


def collect_json_download_urls(contents_api_url: str) -> list[JsonFileItem]:
    entries = http_get_json(contents_api_url)
    if not isinstance(entries, list):
        return []

    collected: list[JsonFileItem] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue

        entry_type = entry.get("type")
        if entry_type == "file":
            name = str(entry.get("name", ""))
            path = str(entry.get("path", name))
            download_url = entry.get("download_url")
            if name.lower().endswith(".json") and isinstance(download_url, str):
                collected.append(JsonFileItem(name=name, path=path, download_url=download_url))
        elif entry_type == "dir":
            child_url = entry.get("url")
            if isinstance(child_url, str):
                collected.extend(collect_json_download_urls(child_url))

    return collected


def parse_software_entries(payload: Any) -> list[SoftwareEntry]:
    entries: list[SoftwareEntry] = []

    if isinstance(payload, dict) and isinstance(payload.get("Software"), list):
        for raw in payload["Software"]:
            if not isinstance(raw, dict):
                continue
            name = raw.get("Name")
            if not isinstance(name, str) or not name.strip():
                continue
            tags_raw = raw.get("Tags")
            tags = [str(tag) for tag in tags_raw if isinstance(tag, str)] if isinstance(tags_raw, list) else []
            entries.append(
                SoftwareEntry(
                    name=name.strip(),
                    description=str(raw.get("Description", "")).strip(),
                    tags=tags,
                    file_name=(str(raw.get("FileName")).strip() if raw.get("FileName") else None),
                    uri=(str(raw.get("Uri")).strip() if raw.get("Uri") else None),
                    hash_value=(str(raw.get("Hash")).strip() if raw.get("Hash") else None),
                    platform=(str(raw.get("Platform")).strip() if raw.get("Platform") else None),
                )
            )
        return entries

    # Fallback for non-FRC schemas.
    url_re = re.compile(r"^https?://", re.IGNORECASE)
    name_key_re = re.compile(r"(name|title|software|app|friendly)", re.IGNORECASE)
    seen: set[str] = set()

    def maybe_add(value: str) -> None:
        text = value.strip()
        if not text or url_re.match(text):
            return
        lowered = text.lower()
        if lowered in seen:
            return
        seen.add(lowered)
        entries.append(SoftwareEntry(text, "", [], None, None, None, None))

    def walk(node: Any, key_hint: str | None = None) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item, key_hint)
            return

        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(key, str) and isinstance(value, str) and name_key_re.search(key):
                    maybe_add(value)
                if isinstance(value, (dict, list)):
                    walk(value, str(key))
                elif isinstance(value, str) and key_hint and name_key_re.search(key_hint):
                    maybe_add(value)

    walk(payload)
    return entries


class JsonListWorker(QThread):
    completed = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, repo_api_lists_url: str) -> None:
        super().__init__()
        self.repo_api_lists_url = repo_api_lists_url

    def run(self) -> None:
        try:
            json_files = sorted(collect_json_download_urls(self.repo_api_lists_url), key=lambda item: item.path.lower())
            self.completed.emit(json_files)
        except Exception as exc:
            self.failed.emit(str(exc))


class SoftwareWorker(QThread):
    completed = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, download_url: str) -> None:
        super().__init__()
        self.download_url = download_url

    def run(self) -> None:
        try:
            payload = http_get_json(self.download_url)
            entries = parse_software_entries(payload)
            self.completed.emit(entries)
        except Exception as exc:
            self.failed.emit(str(exc))


class ItemDownloadWorker(QThread):
    progress = pyqtSignal(int, int)
    status = pyqtSignal(int, str)
    completed = pyqtSignal(int, bool, str)
    failed = pyqtSignal(int, str)

    def __init__(self, item_index: int, entry: SoftwareEntry, target_dir: Path) -> None:
        super().__init__()
        self.item_index = item_index
        self.entry = entry
        self.target_dir = target_dir

    @staticmethod
    def safe_filename(name: str) -> str:
        return re.sub(r'[<>:"/\\|?*]', "_", name)

    @staticmethod
    def expected_hash_algo(hash_value: str) -> str | None:
        if len(hash_value) == 32:
            return "md5"
        if len(hash_value) == 40:
            return "sha1"
        if len(hash_value) == 64:
            return "sha256"
        return None

    @staticmethod
    def move_file(src: Path, dst: Path) -> None:
        if dst.exists():
            dst.unlink()
        src.replace(dst)

    def download_with_resume(self, uri: str, temp_path: Path) -> None:
        max_retries = 5
        backoff_seconds = 2

        for attempt in range(1, max_retries + 1):
            if self.isInterruptionRequested():
                raise RuntimeError("Canceled")

            existing_size = temp_path.stat().st_size if temp_path.exists() else 0
            headers = {"User-Agent": USER_AGENT}
            if existing_size > 0:
                headers["Range"] = f"bytes={existing_size}-"

            req = urllib.request.Request(uri, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=300) as resp:
                    status = getattr(resp, "status", None)
                    if existing_size > 0 and status == 200:
                        # Server ignored Range request; restart from scratch.
                        temp_path.unlink(missing_ok=True)
                        existing_size = 0

                    content_length = int(resp.headers.get("Content-Length", "0") or 0)
                    total_size = existing_size + content_length if content_length > 0 else 0
                    downloaded = existing_size

                    with temp_path.open("ab" if existing_size > 0 else "wb") as out_file:
                        while True:
                            if self.isInterruptionRequested():
                                raise RuntimeError("Canceled")
                            chunk = resp.read(1024 * 1024)
                            if not chunk:
                                break
                            out_file.write(chunk)
                            downloaded += len(chunk)
                            if total_size > 0:
                                percent = int(min(100, (downloaded / total_size) * 100))
                                self.progress.emit(self.item_index, percent)
                return
            except (TimeoutError, urllib.error.URLError, urllib.error.HTTPError, OSError) as exc:
                if attempt >= max_retries:
                    raise RuntimeError(f"Download failed after {max_retries} attempts: {exc}") from exc
                self.status.emit(self.item_index, f"Retry {attempt}/{max_retries}...")
                time.sleep(backoff_seconds * attempt)

    def run(self) -> None:
        try:
            self.target_dir.mkdir(parents=True, exist_ok=True)
            if not self.entry.uri:
                self.completed.emit(self.item_index, False, "No download URI")
                return

            self.progress.emit(self.item_index, 0)
            self.status.emit(self.item_index, "Downloading")

            file_name = self.entry.file_name
            if not file_name:
                parsed = urllib.parse.urlparse(self.entry.uri)
                file_name = Path(parsed.path).name or f"{self.entry.name}.bin"
            file_name = self.safe_filename(file_name)
            destination = self.target_dir / file_name
            temp_destination = destination.with_suffix(destination.suffix + ".part")
            self.download_with_resume(self.entry.uri, temp_destination)
            if self.isInterruptionRequested():
                self.completed.emit(self.item_index, False, "Canceled")
                return
            self.move_file(temp_destination, destination)

            if self.entry.hash_value:
                algo = self.expected_hash_algo(self.entry.hash_value)
                if algo:
                    digest = hashlib.new(algo)
                    with destination.open("rb") as file_obj:
                        for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
                            digest.update(chunk)
                    if digest.hexdigest().lower() != self.entry.hash_value.lower():
                        self.completed.emit(self.item_index, False, "Hash mismatch")
                        return

            self.progress.emit(self.item_index, 100)
            self.status.emit(self.item_index, "Done")
            self.completed.emit(self.item_index, True, "Success")
        except Exception as exc:
            self.failed.emit(self.item_index, str(exc))


class VerifyWorker(QThread):
    item_progress = pyqtSignal(int, int)
    item_status = pyqtSignal(int, str)
    completed = pyqtSignal(int, int, int, list)
    failed = pyqtSignal(str)

    def __init__(self, entries: list[SoftwareEntry], target_dir: Path) -> None:
        super().__init__()
        self.entries = entries
        self.target_dir = target_dir

    def run(self) -> None:
        ok_count = 0
        fail_count = 0
        missing_count = 0
        failed_indices: list[int] = []
        try:
            for idx, entry in enumerate(self.entries):
                if self.isInterruptionRequested():
                    break

                if not entry.file_name or not entry.hash_value:
                    self.item_status.emit(idx, "No MD5 metadata")
                    continue

                if len(entry.hash_value) != 32:
                    self.item_status.emit(idx, "Non-MD5 hash")
                    continue

                file_path = self.target_dir / entry.file_name
                if not file_path.exists():
                    self.item_status.emit(idx, "Missing file")
                    missing_count += 1
                    failed_indices.append(idx)
                    continue

                total_size = file_path.stat().st_size
                read_size = 0
                digest = hashlib.md5()
                self.item_status.emit(idx, "Verifying")
                self.item_progress.emit(idx, 0)
                with file_path.open("rb") as f:
                    for chunk in iter(lambda: f.read(1024 * 1024), b""):
                        if self.isInterruptionRequested():
                            break
                        digest.update(chunk)
                        read_size += len(chunk)
                        if total_size > 0:
                            self.item_progress.emit(idx, int(min(100, (read_size / total_size) * 100)))

                if self.isInterruptionRequested():
                    break

                if digest.hexdigest().lower() == entry.hash_value.lower():
                    self.item_status.emit(idx, "MD5 OK")
                    self.item_progress.emit(idx, 100)
                    ok_count += 1
                else:
                    self.item_status.emit(idx, "MD5 Mismatch")
                    fail_count += 1
                    failed_indices.append(idx)

            self.completed.emit(ok_count, fail_count, missing_count, failed_indices)
        except Exception as exc:
            self.failed.emit(str(exc))


class MainWindow(QMainWindow):
    def __init__(self, repo_api_lists_url: str) -> None:
        super().__init__()
        self.repo_api_lists_url = repo_api_lists_url
        self.setWindowTitle("CSA USB Downloader")
        self.resize(1080, 760)

        self.status_label = QLabel("Step 1: Fetch JSON list from repository.")
        self.fetch_json_button = QPushButton("Step 1: Fetch JSON List")
        self.json_file_combo = QComboBox()
        self.json_file_combo.setEnabled(False)
        self.json_file_combo.addItem("Select JSON file...")
        self.load_software_button = QPushButton("Step 2: Load Software From Selected JSON")
        self.load_software_button.setEnabled(False)

        self.tag_filter_label = QLabel("Step 3: Select by Tag")
        self.tag_filter_combo = QComboBox()
        self.tag_filter_combo.setEnabled(False)
        self.tag_filter_combo.addItem("All Tags")
        self.select_all_button = QPushButton("Select All (Visible)")
        self.deselect_all_button = QPushButton("Deselect All (Visible)")
        self.select_all_button.setEnabled(False)
        self.deselect_all_button.setEnabled(False)

        self.software_list_label = QLabel("Software")
        self.software_list_widget = QListWidget()

        self.folder_label = QLabel("Step 4: Choose download folder")
        self.folder_path_label = QLabel("No folder selected")
        self.pick_folder_button = QPushButton("Step 4: Select Folder")

        self.download_button = QPushButton("Step 5: Download Selected")
        self.download_button.setEnabled(False)
        self.verify_button = QPushButton("Step 6: Verify MD5")
        self.verify_button.setEnabled(False)
        self.cancel_download_button = QPushButton("Cancel Download")
        self.cancel_download_button.setEnabled(False)
        self.max_tasks_label = QLabel("Max Parallel Downloads")
        self.max_tasks_combo = QComboBox()
        for value in ("1", "2", "3", "4", "5", "6"):
            self.max_tasks_combo.addItem(value)
        self.max_tasks_combo.setCurrentText("3")

        tag_layout = QHBoxLayout()
        tag_layout.addWidget(self.tag_filter_label)
        tag_layout.addWidget(self.tag_filter_combo)
        tag_layout.addWidget(self.select_all_button)
        tag_layout.addWidget(self.deselect_all_button)

        folder_layout = QHBoxLayout()
        folder_layout.addWidget(self.pick_folder_button)
        folder_layout.addWidget(self.folder_path_label)

        download_layout = QHBoxLayout()
        download_layout.addWidget(self.download_button)
        download_layout.addWidget(self.verify_button)
        download_layout.addWidget(self.cancel_download_button)
        download_layout.addWidget(self.max_tasks_label)
        download_layout.addWidget(self.max_tasks_combo)

        root = QVBoxLayout()
        root.addWidget(self.status_label)
        root.addWidget(self.fetch_json_button)
        root.addWidget(self.json_file_combo)
        root.addWidget(self.load_software_button)
        root.addWidget(self.software_list_label)
        root.addWidget(self.software_list_widget)
        root.addLayout(tag_layout)
        root.addWidget(self.folder_label)
        root.addLayout(folder_layout)
        root.addLayout(download_layout)

        container = QWidget()
        container.setLayout(root)
        self.setCentralWidget(container)

        self.fetch_json_button.clicked.connect(self.fetch_json_list)
        self.json_file_combo.currentIndexChanged.connect(self.on_json_selection_changed)
        self.load_software_button.clicked.connect(self.load_selected_json)
        self.tag_filter_combo.currentTextChanged.connect(self.on_tag_toggled)
        self.select_all_button.clicked.connect(self.select_all_visible)
        self.deselect_all_button.clicked.connect(self.deselect_all_visible)
        self.pick_folder_button.clicked.connect(self.pick_folder)
        self.download_button.clicked.connect(self.download_selected)
        self.verify_button.clicked.connect(self.verify_md5)
        self.cancel_download_button.clicked.connect(self.cancel_download)

        self.json_files: list[JsonFileItem] = []
        self.software_entries: list[SoftwareEntry] = []
        self.checked_indices: set[int] = set()
        self.download_folder: Path | None = None
        self.progress_by_index: dict[int, int] = {}
        self.status_by_index: dict[int, str] = {}

        self.progress_widgets: dict[int, QProgressBar] = {}
        self.status_widgets: dict[int, QLabel] = {}

        self.list_worker: JsonListWorker | None = None
        self.software_worker: SoftwareWorker | None = None

        self.pending_download_indices: list[int] = []
        self.active_download_workers: dict[int, ItemDownloadWorker] = {}
        self.download_cancel_requested = False
        self.download_success_count = 0
        self.download_fail_count = 0
        self.successful_download_indices: set[int] = set()
        self.verify_worker: VerifyWorker | None = None

    def fetch_json_list(self) -> None:
        self.fetch_json_button.setEnabled(False)
        self.load_software_button.setEnabled(False)
        self.json_file_combo.setEnabled(False)
        self.json_file_combo.blockSignals(True)
        self.json_file_combo.clear()
        self.json_file_combo.addItem("Select JSON file...")
        self.json_file_combo.blockSignals(False)

        self.software_entries.clear()
        self.checked_indices.clear()
        self.progress_by_index.clear()
        self.status_by_index.clear()
        self.refresh_software_list()

        self.status_label.setText("Fetching JSON file list from repository...")
        self.list_worker = JsonListWorker(self.repo_api_lists_url)
        self.list_worker.completed.connect(self.on_json_list_completed)
        self.list_worker.failed.connect(self.on_request_failed)
        self.list_worker.finished.connect(lambda: self.fetch_json_button.setEnabled(True))
        self.list_worker.start()

    def on_json_list_completed(self, files: list[JsonFileItem]) -> None:
        self.json_files = files
        if not files:
            self.status_label.setText("No JSON files found in Lists folder.")
            return

        self.json_file_combo.blockSignals(True)
        self.json_file_combo.clear()
        self.json_file_combo.addItem("Select JSON file...")
        for file_item in files:
            self.json_file_combo.addItem(file_item.path)
        self.json_file_combo.blockSignals(False)
        self.json_file_combo.setEnabled(True)
        self.status_label.setText(f"Step 2: Select JSON from dropdown and load. Found {len(files)} files.")

    def on_json_selection_changed(self, index: int) -> None:
        self.load_software_button.setEnabled(index > 0)

    def load_selected_json(self) -> None:
        combo_index = self.json_file_combo.currentIndex()
        selected_index = combo_index - 1
        if selected_index < 0 or selected_index >= len(self.json_files):
            QMessageBox.warning(self, "Selection Required", "Please select a JSON file first.")
            return

        selected = self.json_files[selected_index]
        self.load_software_button.setEnabled(False)
        self.software_entries.clear()
        self.checked_indices.clear()
        self.progress_by_index.clear()
        self.status_by_index.clear()
        self.refresh_software_list()

        self.status_label.setText(f"Loading software from {selected.path} ...")
        self.software_worker = SoftwareWorker(selected.download_url)
        self.software_worker.completed.connect(self.on_software_loaded)
        self.software_worker.failed.connect(self.on_request_failed)
        self.software_worker.finished.connect(lambda: self.load_software_button.setEnabled(True))
        self.software_worker.start()

    def on_software_loaded(self, entries: list[SoftwareEntry]) -> None:
        self.software_entries = entries
        self.checked_indices.clear()
        self.progress_by_index = {i: 0 for i in range(len(entries))}
        self.status_by_index = {i: "Pending" for i in range(len(entries))}

        if not entries:
            self.status_label.setText("No software entries were found in selected JSON.")
            return

        all_tags = sorted({tag for entry in entries for tag in entry.tags}, key=str.lower)
        self.tag_filter_combo.blockSignals(True)
        self.tag_filter_combo.clear()
        self.tag_filter_combo.addItem("All Tags")
        for tag in all_tags:
            self.tag_filter_combo.addItem(tag)
        self.tag_filter_combo.blockSignals(False)
        self.tag_filter_combo.setEnabled(True)
        self.select_all_button.setEnabled(True)
        self.deselect_all_button.setEnabled(True)

        self.refresh_software_list()
        self.update_download_button_state()
        self.status_label.setText(f"Step 3: Select software with checkboxes. Loaded {len(entries)} entries.")

    def filtered_indices(self) -> list[int]:
        return list(range(len(self.software_entries)))

    def on_tag_toggled(self, selected_tag: str) -> None:
        if not selected_tag or selected_tag == "All Tags":
            return

        for idx, entry in enumerate(self.software_entries):
            if selected_tag in entry.tags and entry.uri:
                if idx in self.checked_indices:
                    self.checked_indices.discard(idx)
                else:
                    self.checked_indices.add(idx)
        self.refresh_software_list()

    def refresh_software_list(self) -> None:
        self.software_list_widget.clear()
        self.progress_widgets.clear()
        self.status_widgets.clear()

        for idx in self.filtered_indices():
            entry = self.software_entries[idx]
            tag_text = f" [{', '.join(entry.tags)}]" if entry.tags else ""
            title = f"{entry.name}{tag_text}"
            if not entry.uri:
                title = f"{title} (no download URI)"

            list_item = QListWidgetItem()
            row_widget = QWidget()
            row_layout = QVBoxLayout(row_widget)
            row_layout.setContentsMargins(4, 4, 4, 4)

            top_row = QHBoxLayout()
            checkbox = QCheckBox(title)
            checkbox.setChecked(idx in self.checked_indices)
            checkbox.setEnabled(bool(entry.uri))
            checkbox.stateChanged.connect(lambda state, item_idx=idx: self.on_row_checkbox_changed(item_idx, state))

            status_label = QLabel(self.status_by_index.get(idx, "Pending"))
            top_row.addWidget(checkbox)
            top_row.addWidget(status_label)

            progress = QProgressBar()
            progress.setRange(0, 100)
            progress.setValue(self.progress_by_index.get(idx, 0))

            row_layout.addLayout(top_row)
            row_layout.addWidget(progress)

            self.software_list_widget.addItem(list_item)
            self.software_list_widget.setItemWidget(list_item, row_widget)
            list_item.setSizeHint(row_widget.sizeHint())

            self.progress_widgets[idx] = progress
            self.status_widgets[idx] = status_label

        self.update_download_button_state()

    def on_row_checkbox_changed(self, idx: int, state: int) -> None:
        if state != 0:
            self.checked_indices.add(idx)
        else:
            self.checked_indices.discard(idx)
        self.update_download_button_state()

    def select_all_visible(self) -> None:
        for idx in self.filtered_indices():
            if self.software_entries[idx].uri:
                self.checked_indices.add(idx)
        self.refresh_software_list()

    def deselect_all_visible(self) -> None:
        for idx in self.filtered_indices():
            self.checked_indices.discard(idx)
        self.refresh_software_list()

    def pick_folder(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "Select Download Folder")
        if not selected:
            return
        self.download_folder = Path(selected)
        self.folder_path_label.setText(str(self.download_folder))
        self.update_download_button_state()
        self.status_label.setText("Step 5: Ready to download selected software.")

    def update_download_button_state(self) -> None:
        has_selection = len(self.checked_indices) > 0
        has_folder = self.download_folder is not None
        has_json = len(self.software_entries) > 0
        busy = bool(self.pending_download_indices) or bool(self.active_download_workers)
        self.download_button.setEnabled(has_selection and has_folder and not busy)
        self.verify_button.setEnabled(has_folder and has_json and not busy and not (self.verify_worker and self.verify_worker.isRunning()))

    def download_selected(self) -> None:
        if self.active_download_workers or self.pending_download_indices:
            return
        if self.download_folder is None:
            QMessageBox.warning(self, "No Folder", "Please choose a download folder first.")
            return

        selected_indices = sorted(idx for idx in self.checked_indices if self.software_entries[idx].uri)
        if not selected_indices:
            QMessageBox.warning(self, "No Selection", "Please check at least one downloadable software entry.")
            return

        self.pending_download_indices = selected_indices
        self.download_cancel_requested = False
        self.download_success_count = 0
        self.download_fail_count = 0
        self.successful_download_indices.clear()
        prevent_system_sleep()

        for idx in selected_indices:
            self.progress_by_index[idx] = 0
            self.status_by_index[idx] = "Queued"
            if idx in self.progress_widgets:
                self.progress_widgets[idx].setValue(0)
            if idx in self.status_widgets:
                self.status_widgets[idx].setText("Queued")

        self.cancel_download_button.setEnabled(True)
        self.max_tasks_combo.setEnabled(False)
        self.status_label.setText(f"Downloading {len(selected_indices)} selected items...")
        self.update_download_button_state()
        self.start_queued_downloads()

    def cancel_download(self) -> None:
        if not self.pending_download_indices and not self.active_download_workers:
            return

        self.download_cancel_requested = True
        self.pending_download_indices.clear()
        for worker in self.active_download_workers.values():
            worker.requestInterruption()
        self.cancel_download_button.setEnabled(False)
        self.status_label.setText("Cancel requested. Stopping download...")
        if not self.active_download_workers:
            allow_system_sleep()

    def start_queued_downloads(self) -> None:
        if self.download_folder is None:
            return

        max_parallel = int(self.max_tasks_combo.currentText())
        while (
            not self.download_cancel_requested
            and self.pending_download_indices
            and len(self.active_download_workers) < max_parallel
        ):
            idx = self.pending_download_indices.pop(0)
            entry = self.software_entries[idx]

            worker = ItemDownloadWorker(idx, entry, self.download_folder)
            worker.progress.connect(self.on_item_progress)
            worker.status.connect(self.on_item_status)
            worker.completed.connect(self.on_item_completed)
            worker.failed.connect(self.on_item_failed)
            worker.finished.connect(lambda item_idx=idx: self.on_item_finished(item_idx))
            self.active_download_workers[idx] = worker
            self.status_by_index[idx] = "Downloading"
            if idx in self.status_widgets:
                self.status_widgets[idx].setText("Downloading")
            worker.start()

    def on_item_progress(self, idx: int, value: int) -> None:
        self.progress_by_index[idx] = value
        if idx in self.progress_widgets:
            self.progress_widgets[idx].setValue(value)

    def on_item_status(self, idx: int, status: str) -> None:
        self.status_by_index[idx] = status
        if idx in self.status_widgets:
            self.status_widgets[idx].setText(status)

    def on_item_completed(self, idx: int, success: bool, message: str) -> None:
        self.status_by_index[idx] = message
        if idx in self.status_widgets:
            self.status_widgets[idx].setText(message)
        if success:
            self.download_success_count += 1
            self.successful_download_indices.add(idx)
            self.progress_by_index[idx] = 100
            if idx in self.progress_widgets:
                self.progress_widgets[idx].setValue(100)
        else:
            self.download_fail_count += 1

    def on_item_failed(self, idx: int, message: str) -> None:
        self.status_by_index[idx] = "Failed"
        self.download_fail_count += 1
        if idx in self.status_widgets:
            self.status_widgets[idx].setText("Failed")
        self.status_label.setText(f"Download error for item {idx + 1}: {message}")

    def on_item_finished(self, idx: int) -> None:
        self.active_download_workers.pop(idx, None)

        if not self.download_cancel_requested:
            self.start_queued_downloads()

        if self.active_download_workers:
            return

        self.max_tasks_combo.setEnabled(True)
        self.cancel_download_button.setEnabled(False)
        self.pending_download_indices.clear()

        if self.download_cancel_requested:
            self.status_label.setText(
                f"Download canceled. Success: {self.download_success_count}, Failed: {self.download_fail_count}"
            )
            QMessageBox.information(
                self,
                "Download Canceled",
                f"Download canceled.\nSuccess: {self.download_success_count}\nFailed: {self.download_fail_count}",
            )
        else:
            self.status_label.setText(
                f"Download finished. Success: {self.download_success_count}, Failed: {self.download_fail_count}"
            )
            QMessageBox.information(
                self,
                "Download Complete",
                f"Download finished.\nSuccess: {self.download_success_count}\nFailed: {self.download_fail_count}",
            )
            for idx in self.successful_download_indices:
                self.checked_indices.discard(idx)
            self.refresh_software_list()

        allow_system_sleep()
        self.update_download_button_state()

    def on_request_failed(self, message: str) -> None:
        self.status_label.setText("Request failed.")
        QMessageBox.critical(self, "Error", message)

    def verify_md5(self) -> None:
        if self.download_folder is None:
            QMessageBox.warning(self, "No Folder", "Please choose a download folder first.")
            return
        if not self.software_entries:
            QMessageBox.warning(self, "No JSON Loaded", "Please load a JSON file first.")
            return
        if self.verify_worker is not None and self.verify_worker.isRunning():
            return

        self.status_label.setText("Verifying MD5 hashes...")
        self.verify_button.setEnabled(False)
        self.verify_worker = VerifyWorker(self.software_entries, self.download_folder)
        self.verify_worker.item_progress.connect(self.on_item_progress)
        self.verify_worker.item_status.connect(self.on_item_status)
        self.verify_worker.completed.connect(self.on_verify_completed)
        self.verify_worker.failed.connect(self.on_verify_failed)
        self.verify_worker.finished.connect(self.update_download_button_state)
        self.verify_worker.start()

    def on_verify_completed(self, ok_count: int, fail_count: int, missing_count: int, failed_indices: list[int]) -> None:
        for idx in failed_indices:
            self.checked_indices.add(idx)
        if failed_indices:
            self.refresh_software_list()
        self.status_label.setText(f"Verify complete. OK: {ok_count}, Fail: {fail_count}, Missing: {missing_count}")
        QMessageBox.information(
            self,
            "Verify Complete",
            f"MD5 verify complete.\nOK: {ok_count}\nFail: {fail_count}\nMissing: {missing_count}",
        )

    def on_verify_failed(self, message: str) -> None:
        self.status_label.setText("Verify failed.")
        QMessageBox.critical(self, "Verify Error", message)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        allow_system_sleep()
        super().closeEvent(event)


def main() -> None:
    try:
        repo_api_lists_url = get_repo_api_lists_url()
    except FileNotFoundError:
        print("Missing config.json file.")
        sys.exit(1)
    except (json.JSONDecodeError, ValueError) as exc:
        print(f"Invalid config.json: {exc}")
        sys.exit(1)

    app = QApplication(sys.argv)
    window = MainWindow(repo_api_lists_url)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
