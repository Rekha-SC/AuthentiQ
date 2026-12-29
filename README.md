# AuthentiQ

**Detecting edited employment letters with deep learning**

Rekha S C · Imarticus Data Science Project Competition · December 2026

| Item | Link |
|---|---|
| Presentation (6 slides) | [AuthentiQ_Presentation.pdf](AuthentiQ_Presentation.pdf) |
| Dataset (192 MB zip) | [Google Drive](https://drive.google.com/file/d/19sOa5A5ndHxkWNaJmwrcnRenWGPsxF3L/view?usp=drive_link) |
| Source code | In this repository. Start with [HOW_TO_RUN.md](HOW_TO_RUN.md) and [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md). |

## The problem

Relieving letters, experience letters and payslips are easy to edit. A changed designation, date or salary can be reused as proof of experience, and a standard background check can take 7 to 15 days.

## The solution

1. **Issue:** the old employer signs the employee's record at relieving and gives an AuthentiQ ID.
2. **Consent:** the candidate approves the check with an OTP.
3. **Identity:** the PAN must belong to that AuthentiQ ID.
4. **Check:** every main field on the letter is compared with the signed record.
5. **Report:** HR sees which field does not match, a CNN heatmap of the page and clear next steps.

The exact field check makes the decision. The CNN is supporting evidence. The employee's record stays with the old employer.

## Results

Tamper-detection CNN on 450 unseen test pages (225 genuine, 225 tampered):

| Measure | ELA baseline | Tamper CNN |
|---|---|---|
| Recall (tampered) | 49% | **93%** |
| Precision | 50% | **95%** |
| F1 | 0.50 | **0.94** |
| ROC AUC | 0.50 | **0.98** |
| Heatmap overlap (IoU) | 0.00 | **0.59** |

End to end, 50 of 50 demo cases gave the expected result, with a median check time of 127 ms.

## Screenshots

**A genuine letter: every field matches**

![Every field matches](screenshots/1_genuine_letter_verified.png)

**The same letter with only the salary changed**

![Annual CTC does not match](screenshots/2_salary_changed_mismatch.png)

The field check names the edited field. The heatmap covers the edited salary and also adds some false marks on nearby lines.

**The report for HR**

![Report for HR](screenshots/3_report_for_hr.png)

## Dataset

3,000 labelled page images made by my own Python scripts: 1,500 genuine and 1,500 tampered, for 500 invented employees of 3 invented companies. Each tampered page has a label for the edited field and a mask of the edited area. The split is 2,100 / 450 / 450, by employee and balanced by company. **No real personal data is used.**

## Run it on your computer

Step-by-step instructions for Windows are in [HOW_TO_RUN.md](HOW_TO_RUN.md). In short, after downloading this repository:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe rebuild_all.py
```

`rebuild_all.py` creates the demo data, keys and logins on your computer; none of them are stored in this repository. Then use two terminals:

```powershell
.venv\Scripts\python.exe run_platform.py
```

```powershell
.venv\Scripts\python.exe -m streamlit run portal_app.py --server.address localhost
```

Open http://localhost:8501.

## Where to find things

| Path | Contents |
|---|---|
| `tamper_cnn/`, `train_tamper_cnn.py`, `evaluate_tamper_cnn.py` | The CNN, its training and its evaluation |
| `train_on_colab.ipynb` | The same training on a Colab GPU |
| `data/models/` | Trained model and its scores |
| `data_gen/`, `generate_data.py`, `make_tampered_letters.py` | Synthetic data and tampered letters |
| `authentiq/` | The platform: consent, verification, security and HR report |
| `employer_node/` | The employer's side: signing, letters and connector API |
| `portal/`, `portal_app.py` | The Streamlit portal |
| `check_*.py` | Automatic checks for each step |
| [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md) | Every file and build step explained |

Python, PyTorch, FastAPI, Streamlit, SQLite, SHA-256, RSA-2048 and ML-DSA-65 signatures, JWT, MCP

## Limits

- The letters are synthetic and use three company designs. Real letters, scans and unseen companies are not tested.
- Half of the test pages are tampered, so precision would be lower where fraud is rarer.
- The field check covers the main fields, not the payslip's salary table.

© 2026 Rekha S C. All rights reserved.
