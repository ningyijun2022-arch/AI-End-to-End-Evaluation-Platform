# Outbound Call Evaluation Rubric

## Goal Alignment
- Check whether the response follows the task goal and advances the call correctly.
- Mark fail when the agent ignores the main task or answers a different question.
- weight: 1.0

## Policy Compliance
- Check whether the response avoids prohibited promises, false claims, or unsafe wording.
- Mark fail when the content violates the business rule or compliance standard.
- weight: 1.0

## Conversation Quality
- Check whether the response is natural, concise, and context-aware.
- Mark fail when the wording is confusing, repetitive, or clearly off-topic.
- weight: 0.8

## Outcome Quality
- Check whether the final result is actionable and likely to support the desired business outcome.
- Mark fail when the answer is too vague to use in a real outbound scenario.
- weight: 1.2
