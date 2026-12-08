FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt requirements-railway.txt ./
RUN pip install --no-cache-dir -r requirements-railway.txt

COPY Maildesk_Gmail/*.py ./Maildesk_Gmail/
COPY Maildesk_Gmail/web/ ./Maildesk_Gmail/web/
COPY Maildesk_Outlook/*.py ./Maildesk_Outlook/
COPY Maildesk_Outlook/templates/ ./Maildesk_Outlook/templates/
COPY Maildesk_Outlook/static/ ./Maildesk_Outlook/static/
COPY railway_start.py railway_profiles.py railway_portal.py ./

USER 10001:10001
CMD ["python", "railway_start.py"]
