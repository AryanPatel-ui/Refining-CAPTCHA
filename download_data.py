"""Fetch the three upstream training datasets into ignored dataset/ paths."""

import argparse
import hashlib
from pathlib import Path
import shutil
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen
import zipfile


ROOT = Path(__file__).resolve().parent / "dataset"
SOURCES = {
    "delbot": (
        "https://github.com/chrisgdt/DELBOT-Mouse/raw/refs/heads/master/python/dataset.tar.gz",
        "dataset.tar.gz",
    ),
    "adserp": (
        "https://zenodo.org/records/15236546/files/mouse-movement-data.zip?download=1",
        "mouse-movement-data.zip",
    ),
    "certh": (
        "https://m4d.iti.gr/wp-content/uploads/2024/04/web_bot_detection_dataset.zip",
        "web_bot_detection_dataset.zip",
    ),
}


def fetch(url: str, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        request = Request(url, headers={"User-Agent": "bot-detection-dataset-downloader/1.0"})
        with urlopen(request, timeout=90) as response, temporary_path.open("wb") as output:
            shutil.copyfileobj(response, output)
        if temporary_path.stat().st_size == 0:
            raise ValueError(f"Empty download from {url}")
        temporary_path.replace(destination)
    finally:
        temporary_path.unlink(missing_ok=True)


def extract_zip(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as source:
        for item in source.infolist():
            target = destination / item.filename
            if not target.resolve().is_relative_to(destination.resolve()):
                raise ValueError(f"Unsafe archive path: {item.filename}")
        source.extractall(destination)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("datasets", nargs="*", choices=tuple(SOURCES),
                        help="default: all three datasets")
    parser.add_argument("--force", action="store_true", help="download again")
    args = parser.parse_args()
    for name in args.datasets or SOURCES:
        url, filename = SOURCES[name]
        destination = ROOT / filename
        extracted = {"adserp": ROOT / "mouse-movement-data",
                     "certh": ROOT / "web_bot_detection_dataset"}.get(name)
        if extracted and extracted.exists() and not args.force and not destination.exists():
            print(f"Using existing {extracted}")
            continue
        if args.force or not destination.exists():
            print(f"Downloading {name} from its publisher...")
            fetch(url, destination)
        else:
            print(f"Using existing {destination}")
        if name == "adserp":
            digest = hashlib.md5(destination.read_bytes()).hexdigest()
            if digest != "7863fea010f4c43162ee2af6d0a89456":
                raise ValueError("AdSERP archive checksum does not match Zenodo")
            if args.force or not extracted.exists():
                extract_zip(destination, ROOT)
        elif name == "certh" and (args.force or not extracted.exists()):
            extract_zip(destination, ROOT)
    print("Training data ready in dataset/")


if __name__ == "__main__":
    main()
