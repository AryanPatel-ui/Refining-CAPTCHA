from pathlib import Path
import pandas as pd

dataset_path = Path(__file__).resolve().parent / "captcha_dataset.csv"
df = pd.read_csv(dataset_path)

print("Dataset information:")
print(df.info())

print("\nMissing values:")
print(df.isnull().sum())

print("\nStatistical summary:")
print(df.describe())

print("\nHuman/Bot distribution:")
print(df["label"].value_counts())

print("\nDuplicate rows:")
print(df.duplicated().sum())