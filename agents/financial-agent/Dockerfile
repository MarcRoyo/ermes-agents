FROM python:3.13-slim

RUN useradd -m -u 1000 user
WORKDIR /home/user/app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY FinancialAgent.py xls_markdown.py journal_entries.py journal_query.py categories.py data_selection_client.py bank_account_query.py bank_accounts.py financial_ids.py financial_goals.py agent_skills.py financial_entry*.py ./

USER user
EXPOSE 9997

CMD ["python3", "-u", "FinancialAgent.py"]
