# Portfolio entry

**Title** (under 70 characters)

AI Agent Security: 5 LLM Exploits Reproduced, Defended, Retested

**Description**

I built an AI customer-support agent with realistic security flaws, broke it with repeatable exploits, and defended it in code. With a scripted stand-in model, retests show four attacks blocked and the prompt injection contained: the model can still be manipulated, but moves no money unless the customer confirms. I also ran each attack 5 times per mode against a small local model (qwen2.5:7b). Three attacks worked on the vulnerable version at least sometimes and none on the fixed one; code visibly stopped two of them, and in the other runs the model did not attempt the attack, so those prove nothing. You get the same kind of report for your agent: severity ratings, evidence, fixes and remaining risks. A demonstration on fictional data, not a client engagement.

**Skill tags**

LLM Security · Penetration Testing · Prompt Injection · Python · API Security
