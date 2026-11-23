# Dataset Documentation

## Overview

**Source:** `dataset/captcha_dataset.csv`  
**Size:** 10,000 records × 10 columns  
**Classes:** Balanced 50/50 split (5,000 humans = 0, 5,000 bots = 1)  
**Missing Values:** None  
**Data Types:** All numeric (int64/float64)

---

## Features

| Feature | Description | Human Mean | Bot Mean | Ratio | Correlation w/ Label |
|---------|-------------|------------|----------|-------|---------------------|
| `mouse_movement_count` | Total mouse movements during session | 113.44 | 17.12 | **6.63x** | **0.719** |
| `avg_mouse_speed` | Average mouse speed (pixels/sec) | 212.78 | 271.38 | 1.28x | 0.170 |
| `mouse_direction_changes` | Number of direction changes | 32.92 | 5.17 | **6.36x** | **0.700** |
| `click_count` | Total clicks | 11.29 | 9.17 | 1.23x | 0.165 |
| `avg_click_interval` | Average ms between clicks | 1,042.39 | 450.83 | 2.31x | 0.427 |
| `typing_speed` | Typing speed (chars/sec) | 200.23 | 106.71 | 1.88x | 0.435 |
| `scroll_count` | Number of scroll actions | 9.47 | 3.64 | 2.60x | 0.537 |
| `session_duration` | Session length (seconds) | 94.46 | 61.04 | 1.55x | 0.368 |
| `request_frequency` | Requests per second | 0.41 | 2.20 | **5.41x** | 0.484 |
| `label` | 0 = human, 1 = bot | — | — | — | — |

---

## Data Quality Assessment

### ✅ Strengths
- Perfectly balanced classes
- Zero missing values
- Consistent numeric types
- Realistic behavioral distinctions

### ⚠️ Issues Found
- **Near-constant columns:** `mouse_direction_changes` (85 unique), `click_count` (35 unique), `scroll_count` (31 unique)
- **Multicollinearity:** `mouse_movement_count` ↔ `mouse_direction_changes` (r=0.968)
- **High correlations:** Multiple features highly correlated with `session_duration`

---

## Feature Discriminability

### Top-Tier Features (Excellent Separation)
1. `mouse_movement_count` — 6.63x ratio, 71.9% correlation with label
2. `mouse_direction_changes` — 6.36x ratio, 70.0% correlation with label
3. `request_frequency` — 5.41x ratio, 48.4% correlation with label

### Mid-Tier Features (Good-to-Very Good)
4. `scroll_count` — 2.60x ratio, 53.7% correlation
5. `avg_click_interval` — 2.31x ratio, 42.7% correlation
6. `typing_speed` — 1.88x ratio, 43.5% correlation
7. `session_duration` — 1.55x ratio, 36.8% correlation

### Low-Tier Features (Fair Separation)
8. `avg_mouse_speed` — 1.28x ratio, 17.0% correlation
9. `click_count` — 1.23x ratio, 16.5% correlation

---

## Recommended Action Plan

### For "Fair" Performance (Minimal Changes)
- Use all 9 features with Random Forest (handles multicollinearity)
- Apply StandardScaler for Logistic Regression

### For "Good" Performance
- **Drop one feature from each highly-correlated pair:**
  - Keep `mouse_movement_count` (drop `mouse_direction_changes`)
  - Keep `session_duration` (drop `click_count` or `scroll_count`)
- This yields 7-8 features

### For "Very Good" Performance
- **Engineered feature set:**
  ```
  mouse_movement_count     (keep)
  request_frequency        (keep)
  session_duration         (keep)
  typing_speed             (keep)
  avg_click_interval       (keep)
  ────────────────────────────────
  mouse_activity_rate      (new: mouse_movement_count / session_duration)
  click_rate               (new: click_count / session_duration)
  ```
- **Drop:** `mouse_direction_changes`, `click_count`, `scroll_count`, `avg_mouse_speed`

---

## Preprocessing Recommendations

| Model | Required Preprocessing |
|-------|----------------------|
| Logistic Regression | StandardScaler + feature selection |
| Random Forest | None (but feature selection recommended) |
| All Models | Consider log-transform for skewed features