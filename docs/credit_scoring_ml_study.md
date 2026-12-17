# Machine-learning credit scoring — short study (gap plan Phase 6)

**Decision asked:** should DECSI replace or supplement the current credit scorecard with a machine-learning model trained on repayment and group-lending data?

**Answer for now: no. Keep the current scorecard in production.** There is not yet enough repayment history to train a model, or to prove it beats the scorecard. The Loan Hub now collects the data needed and can rerun this study at any time with one command.

## What the current scorecard is

An explainable 0–100 score built at appraisal from five pillars: character (qualitative), cash flow, banking behaviour, environmental and social, and collateral. Bands: strong 80+, acceptable 60–79, weak 40–59, unacceptable under 40. Every score stores its pillars and contributions. Each appraisal also stores a versioned feature snapshot (`appraisal_features_v1`). Both were designed so a model could be trained later.

## What a model would learn from

| Input | Where it comes from |
|---|---|
| Score total and the five pillar scores | Appraisal scorecard |
| Amount, term, rate, loan type | Appraisal / basic info |
| DSCR, stressed DSCR, collateral cover | Cash-flow and collateral sheets |
| Credit bureau score, inquiries, past defaults | Bureau check |
| Bounced payments, inflow variability, turnover vs instalment | Banking behaviour (CBS transactions) |
| Group size, cohesion score, savings cover | Group lending (solidarity and group loans) |

**Outcome ("bad loan"):** the loan reached 61–90 days past due or NPL at any time, or a reschedule was approved. Only loans with at least 6 months on book get an outcome; newer loans are left out.

No names, phone numbers, ID numbers or loan numbers go into the study data. Each loan gets a one-way pseudonym. Sex, religion and ethnicity are not used and must not be added.

## Method

1. **Backtest the scorecard:** AUC and Gini (how well the score ranks bad loans below good ones), and bad rate per band. Bad rates should rise from strong to unacceptable. Individual and group loans are reported separately.
2. **Challenger:** a regularised logistic regression on the inputs above, with 5-fold cross-validation. The scorecard is scored on the same folds.
3. **Rule:**
   - **Not enough data:** fewer than **500** loans with an outcome or **50** bad loans. Keep the scorecard.
   - **Challenger clearly better:** its AUC beats the scorecard's by **0.03** or more. Run it in shadow beside the scorecard (shown to nobody, compared monthly) for at least two quarters before any production decision.
   - **Otherwise:** keep the scorecard.

Logistic regression is chosen on purpose. Its coefficients can be explained to the credit committee and the National Bank, and it needs no new libraries on the server. Tree models (gradient boosting) are only worth trying once there are a few thousand outcomes.

## Data gaps found, and what was done

- **Arrears history was not kept.** Only today's arrears status was stored, so "ever 60+ days late" could not be measured. Fixed: every arrears status change on the collections screen is now logged (`LoanArrearsEvent`).
- **Better source later:** days past due synced monthly from Temenos would be more complete than manual status changes. This should be added when the CBS outstanding API reports DPD per loan.
- **Group outcomes:** solidarity loans give one outcome per member, and group loans one per group. The study reports them separately, because a joint guarantee changes how members repay.

## How to run it

```bash
docker compose exec web python manage.py credit_scoring_study --out /app/backups/scoring_study
```

This writes `study_dataset.csv` (de-identified), `study_results.json` and `study_results.md`. It changes nothing in the database. Rerun every quarter. The first time the verdict is not "insufficient data", bring the report to the credit committee.

## Recommendation

1. Keep the current scorecard as the decision tool.
2. Keep arrears history complete: officers update arrears status on the collections screen, and Temenos DPD sync is added when available.
3. Rerun the study every quarter. Expect enough history about 12–18 months after go-live, depending on volume and default rate.
4. If a challenger qualifies, run it in shadow, check it is fair across branches and between group and individual loans, then decide.
