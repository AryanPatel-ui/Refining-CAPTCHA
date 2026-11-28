"""Train a first Random Forest and evaluate it on synthetic validation sessions."""

from pathlib import Path
from tempfile import NamedTemporaryFile

import joblib
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.metrics import confusion_matrix
from sklearn.model_selection import train_test_split
from sklearn.pipeline import make_pipeline

DATASET = Path(__file__).resolve().parent / "dataset" / "captcha_dataset.csv"
MODEL_PATH = Path(__file__).resolve().parent / "models" / "random_forest.joblib"
THRESHOLD = 0.6
FEATURES = [
    "session_duration_s",
    "mouse_movement_count",
    "avg_mouse_speed",
    "mouse_direction_changes",
    "click_count",
    "avg_click_interval",
    "avg_key_interval_ms",
    "scroll_count",
    "request_frequency",
]


def main():
    sessions = pd.read_csv(DATASET)
    inputs = sessions[FEATURES]
    labels = sessions["label"]

    # Keep the same human/bot balance in each group.
    train_x, held_out_x, train_y, held_out_y = train_test_split(
        inputs, labels, test_size=0.30, stratify=labels, random_state=42
    )
    validation_x, test_x, validation_y, _test_y = train_test_split(
        held_out_x, held_out_y, test_size=0.50, stratify=held_out_y, random_state=42
    )
    print(f"Sessions: {len(train_x)} training, {len(validation_x)} validation, "
          f"{len(test_x)} reserved for the final test.")

    # Learn replacements for empty cells using only the training sessions.
    model = make_pipeline(
        SimpleImputer(strategy="median", add_indicator=True),
        RandomForestClassifier(n_estimators=200, random_state=42),
    )
    model.fit(train_x, train_y)

    # Class 1 is the bot label. Flag scores at or above the threshold.
    bot_scores = model.predict_proba(validation_x)[:, 1]
    predictions = (bot_scores >= THRESHOLD).astype(int)
    matrix = confusion_matrix(validation_y, predictions, labels=[0, 1])
    passed, flagged = matrix[0]
    missed, caught = matrix[1]
    print(f"Validation outcomes at threshold {THRESHOLD}:")
    print(f"  Human sessions: {passed} passed, {flagged} flagged "
          f"({flagged / (passed + flagged):.1%} flagged)")
    print(f"  Bot sessions:   {missed} missed, {caught} caught "
          f"({caught / (missed + caught):.1%} caught)")

    artifact = {"pipeline": model, "features": FEATURES, "threshold": THRESHOLD}
    MODEL_PATH.parent.mkdir(exist_ok=True)
    with NamedTemporaryFile(dir=MODEL_PATH.parent, delete=False) as stream:
        temporary_path = Path(stream.name)
    try:
        joblib.dump(artifact, temporary_path, compress=3)
        temporary_path.replace(MODEL_PATH)
    finally:
        temporary_path.unlink(missing_ok=True)
    print(f"Saved trained model to {MODEL_PATH}")


if __name__ == "__main__":
    main()
