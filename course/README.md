# PitWall course: learn the whole project, class by class

14 sessions of about 2 hours. Each session is one notebook: run it on your laptop and write notes by hand as you go.

## How to start a session
1. Open the project folder `f1_qatar_2026` in VS Code (or run `jupyter notebook` there).
2. Open `course/Session_XX_....ipynb`.
3. Run cells one by one with `Shift + Enter`. Read the output before moving on.
4. Copy every **✍️ Write in your notes** box into your notebook.
5. Try every **🧪 Your turn** exercise for 5 minutes before you look at the solutions at the bottom.

Each topic in your notes: **Concept → Why it matters → How (key code) → Pitfall → F1 example.**

## Sessions
| # | Session | Notebook | You will be able to |
|---|---|---|---|
| 1 | Project tour and pandas | `Session_01_Project_Tour_and_Pandas.ipynb` | explain PitWall in 60 s; load, filter, group, join and plot data |
| 2 | Data mining I: REST APIs (Jolpica) | coming next | fetch, page through, cache and handle rate limits |
| 3 | Data mining II: FastF1 laps, tyres, telemetry | | pull session data and understand every column |
| 4 | Data engineering: DuckDB, SQL, star schema | | write joins and window functions, design fact/dim tables |
| 5 | Data cleaning | | filter laps, fuel-correct, apply the 107% rule, spot outliers |
| 6 | EDA and visualization | | pick the right chart and tell a story with data |
| 7 | Statistics and regression | | model tyre wear with OLS and confidence intervals |
| 8 | Unsupervised ML: k-means | | cluster circuits, scale features, choose k |
| 9 | Probability and Monte Carlo | | simulate races, scenarios, strategy and undercuts |
| 10 | Predictive modelling and evaluation | | avoid leakage, use log-loss/Brier and baselines, walk-forward testing |
| 11 | BI: Power BI and dashboards | | build the model, write DAX, design the dashboard |
| 12 | Real-time systems | | WebSockets, the live feed, FastAPI, login security |
| 13 | Deployment | | Docker, free hosting, pipelines, git workflow |
| 14 | Big data with PySpark, plus capstone | | process GBs of telemetry, rebuild one piece alone |

## Before session 1
```
pip install -r requirements.txt
python pitwall/run_all.py
```
The second command builds the data the lessons use (a few minutes the first time).
