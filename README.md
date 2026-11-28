# Passive CAPTCHA Replacement System

This academic project explores whether a website can let a visit proceed or ask for verification using signals such as mouse movement, click timing, and request frequency. It is inspired by UIDAI's passive CAPTCHA replacement problem statement.

**Current status:** A trained Random Forest scores sessions offline. It achieved **96.60% accuracy on 1,500 held-out synthetic visits**. FastAPI serves predictions through `POST /predict`. The [local demo](http://127.0.0.1:8000/demo) scores a live form submission and displays all nine measurements. Server-side authorization and accessible verification are next.

## Run locally

From the project root, create a Python environment and install the project dependencies. The development environment uses Python 3.14.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r learnings/requirements.txt
```

To start the existing API:

```bash
fastapi dev main.py
```

Open the [interactive API docs](http://127.0.0.1:8000/docs) to try `POST /predict`, `GET /`, and `GET /about`. For a prediction, submit the nine measurements as JSON and use `null` for unavailable values. The response includes the bot score, saved threshold, and an `allow` or `verify` decision.

## Dataset and training

The included CSV contains 5,000 simulated human visits and 5,000 simulated bot visits. Each row has nine measurements covering session duration, mouse movement, clicks, typing intervals, scrolling, and requests per second. The label is 0 for a human and 1 for a bot. A blank interval means there were too few events to measure it. For example, one click has a count of one and no interval. [Dataset definitions](dataset/dataset.md)

To reproduce the dataset, run `python dataset/build_dataset.py`. This replaces `dataset/captcha_dataset.csv`. To train on the included CSV, run:

```bash
python train.py
```

Training uses 7,000 visits and prints results for 1,500 validation visits. The script fits a 200-tree Random Forest, learns how to handle missing values from the training rows, and saves the pipeline, feature order, and cutoff to `models/random_forest.joblib`. A successful training run replaces that file. The remaining 1,500 visits were reserved for final evaluation.

## Model results

A bot score of **0.6 or higher** is flagged. On validation, raising the cutoff from 0.5 to 0.6 reduced human visits flagged from 46 to 26 and bots caught from 730 to 714.

| Synthetic evaluation set | Accuracy | Human visits flagged | Bot visits caught |
|---|---:|---:|---:|
| Validation | 95.87% | 26 of 750 | 714 of 750 |
| Held-out test | 96.60% | 16 of 750 | 715 of 750 |

Short visits and visits with no mouse movement accounted for 41 of the 51 test errors. Adding mouse movements per second left validation accuracy unchanged, so the saved model uses the original nine inputs. Performance on real visitors remains unmeasured. [Experiment report](learnings/mouse-rate-experiment.txt)

## Prototype roadmap

1. **Prediction API (implemented).** FastAPI loads the saved pipeline at startup and scores individual sessions.
2. **Browser demo (implemented).** Open `/demo` to start a visit, interact with the form, then submit to see the score and decision. The server combines seven browser measurements with duration and request frequency. Only one logical form submission counts, so the rate is one divided by elapsed seconds. Session start, static files, and retries are excluded. The local single-process server holds visits in memory for up to 30 minutes from start. Each tab has its own visit, and a retry returns the first successful result.
3. **Authorization and verification.** Build on the demo’s anonymous session cookie. The server will allow a submission below the saved cutoff and require accessible verification at or above it. Tie approval to one session and one submission, expire it, and check it before completing the protected action.
4. **Storage.** Keep active sessions in memory for the single-process demo. Use SQLite for consented evaluation records, keeping model scores, verification outcomes, and independently known labels separate. Move shared session state to PostgreSQL if deployment needs multiple server processes.
5. **End-to-end and real-session testing.** Exercise the allow and verify paths, including short, touch, and keyboard-only visits. Evaluate real-session performance and test whether another observation improves uncertain decisions.

The [project checklist](learnings/remaining.md) tracks implementation tasks. The [learning notes](learnings/learnings.txt) explain the dataset and model decisions in plain language.
