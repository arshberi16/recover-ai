import uuid
import random
from datetime import datetime, timedelta
from typing import Optional
from sqlalchemy.orm import Session
from sqlalchemy import func, or_, text
from app.models import Customer, Transaction, RecoveryPrediction, BusinessInsight

FIRST_NAMES = ["Aarav", "Priya", "Rohan", "Ananya", "Vikram", "Sneha", "Aditya", "Kavya", "Kabir", "Meera", "Arjun", "Diya", "Rahul", "Ishita", "Siddharth", "Pooja", "Varun", "Riya", "Karan", "Tanvi", "Vivaan", "Nikhil", "Aditi", "Manav", "Simran", "Harsh", "Isha", "Dev", "Neha", "Kunal"]
LAST_NAMES = ["Sharma", "Patel", "Verma", "Gupta", "Singh", "Reddy", "Nair", "Joshi", "Chopra", "Mehta", "Iyer", "Rao", "Deshmukh", "Kapoor", "Bhatia", "Malhotra", "Bansal", "Khanna", "Sethi", "Agrawal"]
COMPANY_DOMAINS = ["techcorp.in", "nexusdigital.co.in", "cloudscale.io", "fintechone.in", "payflow.co", "quickretail.com", "enterprise.in", "shopnova.in", "finbridge.co.in"]

PAYMENT_METHODS = ["UPI", "Credit Card", "Debit Card", "NetBanking", "Wallet"]
BANKS = ["HDFC", "ICICI", "SBI", "Axis", "Kotak"]
FAILURE_REASONS = [
    "Bank Timeout",
    "Insufficient Funds",
    "Bank Decline",
    "Network Error",
    "Payment Gateway Error",
    "Card Expired",
    "Daily Limit Exceeded",
    "Authentication Failed"
]

CUSTOMER_SEGMENTS = ["Premium", "Regular", "New", "High Risk"]

def generate_customers(db: Session, count: int = 250, owner_email: str = "admin@recoverai.io") -> list:
    existing = db.query(Customer).filter(
        or_(
            Customer.phone == owner_email,
            Customer.phone.ilike(f"%{owner_email}%")
        )
    ).all()
    if existing and len(existing) >= count:
        return existing

    all_codes = set(r[0] for r in db.query(Customer.customer_code).all())
    customers = list(existing)

    idx = len(all_codes) + 1
    while len(customers) < count:
        code = f"CUST-{1000 + idx}"
        while code in all_codes:
            idx += 1
            code = f"CUST-{1000 + idx}"
        all_codes.add(code)
        idx += 1

        fn = random.choice(FIRST_NAMES)
        ln = random.choice(LAST_NAMES)
        domain = random.choice(COMPANY_DOMAINS)
        email = f"{fn.lower()}.{ln.lower()}.{code.lower()}@{domain}"
        
        segment = random.choices(CUSTOMER_SEGMENTS, weights=[0.25, 0.45, 0.20, 0.10])[0]
        
        if segment == "Premium":
            success_rate = round(random.uniform(92.0, 99.0), 1)
        elif segment == "Regular":
            success_rate = round(random.uniform(80.0, 92.0), 1)
        elif segment == "New":
            success_rate = round(random.uniform(70.0, 85.0), 1)
        else:
            success_rate = round(random.uniform(40.0, 68.0), 1)

        c = Customer(
            id=uuid.uuid4(),
            customer_code=code,
            name=f"{fn} {ln}",
            email=email,
            phone=owner_email,
            customer_segment=segment,
            historical_success_rate=success_rate,
            success_rate=success_rate,
            total_transactions=0,
            successful_transactions=0,
            failed_transactions=0,
            total_transaction_value=0.0
        )
        db.add(c)
        customers.append(c)
    
    db.commit()
    return customers

def _build_recommended_action(reason: str, prob: float, amount: float, priority: str) -> str:
    if reason in ["Bank Timeout", "Network Error", "Payment Gateway Error"]:
        return "Initiate Automated Off-Peak Retry"
    if reason == "Bank Decline" and prob >= 75.0:
        return "Initiate Instant Payment Retry"
    if amount >= 25000 and priority == "High":
        return "Send Smart Email Recovery Notification Link"
    if reason == "Insufficient Funds":
        return "Schedule Auto-Retry (24-48h)"
    return "Contact Customer via Support Operations"

def _refresh_stale_timestamps(db: Session, owner_email: str = "admin@recoverai.io") -> int:
    """
    If existing sample data has aged (> 2 days since newest record), shift timestamps forward
    in a single set-based SQL update so sample telemetry stays active inside Today / 7d / 30d windows.
    """
    now = datetime.utcnow()
    owner_like = f"%{owner_email}%"
    max_ts = (
        db.query(func.max(Transaction.transaction_timestamp))
        .join(Customer)
        .filter(
            or_(
                Customer.phone == owner_email,
                Customer.phone.ilike(owner_like)
            )
        )
        .scalar()
    )
    if not max_ts or (now - max_ts).total_seconds() <= 2 * 86400:
        return 0

    shift_secs = int((now - max_ts - timedelta(minutes=15)).total_seconds())
    if shift_secs <= 0:
        return 0

    dialect = db.bind.dialect.name if db.bind else "sqlite"
    if dialect == "postgresql":
        res = db.execute(
            text("""
                UPDATE transactions
                SET
                    transaction_timestamp = LEAST(:now_dt, transaction_timestamp + make_interval(secs => :shift_secs)),
                    transaction_hour = EXTRACT(HOUR FROM LEAST(:now_dt, transaction_timestamp + make_interval(secs => :shift_secs)))::int,
                    recovered_at = CASE
                        WHEN recovered_at IS NOT NULL THEN LEAST(:now_dt, recovered_at + make_interval(secs => :shift_secs))
                        ELSE NULL
                    END,
                    updated_at = :now_dt
                WHERE customer_id IN (
                    SELECT id FROM customers WHERE phone = :owner_email OR phone ILIKE :owner_like
                )
            """),
            {
                "now_dt": now,
                "shift_secs": shift_secs,
                "owner_email": owner_email,
                "owner_like": owner_like,
            },
        )
        db.commit()
        return res.rowcount or 0

    shift_delta = timedelta(seconds=shift_secs)
    txns = (
        db.query(Transaction)
        .join(Customer)
        .filter(
            or_(
                Customer.phone == owner_email,
                Customer.phone.ilike(owner_like)
            )
        )
        .all()
    )
    for t in txns:
        if t.transaction_timestamp:
            new_ts = min(now - timedelta(minutes=5), t.transaction_timestamp + shift_delta)
            t.transaction_timestamp = new_ts
            t.transaction_hour = new_ts.hour
            if t.recovered_at:
                t.recovered_at = min(now, t.recovered_at + shift_delta)
    db.commit()
    return len(txns)

def generate_sample_transactions_batch(
    db: Session,
    count: int = 200,
    owner_email: str = "admin@recoverai.io",
    days_span: int = 30
) -> int:
    """
    Generates and bulk-inserts `count` fresh sample transactions distributed over `days_span` days up to now.
    """
    owner_clean = owner_email.strip().lower()
    if owner_clean in ["test", "test@recoverai.io", "admin", "admin@recoverai.io"]:
        owner_clean = "admin@recoverai.io"

    customers = generate_customers(db, count=max(120, min(300, count // 3)), owner_email=owner_clean)
    now = datetime.utcnow()

    # Find highest existing numeric TXN ID to guarantee uniqueness
    existing_ids = set(r[0] for r in db.query(Transaction.transaction_id).all())
    next_num = 10000
    for tid in existing_ids:
        if tid and tid.startswith("TXN-"):
            try:
                val = int(tid.split("-")[1])
                if val >= next_num:
                    next_num = val + 1
            except Exception:
                pass

    failure_code_map = {
        "Bank Timeout": "TIM-91",
        "Insufficient Funds": "INS-51",
        "Bank Decline": "DEC-05",
        "Network Error": "NET-96",
        "Payment Gateway Error": "GW-92",
        "Card Expired": "EXP-54",
        "Daily Limit Exceeded": "LIM-61",
        "Authentication Failed": "AUTH-65"
    }

    transactions_dicts = []
    predictions_dicts = []

    for i in range(count):
        cust = random.choice(customers)

        # Bias slightly toward recent days so Today and Last 7 Days are rich
        r = random.random()
        if r < 0.08:
            days_ago = 0
        elif r < 0.35:
            days_ago = random.randint(1, min(7, days_span))
        else:
            days_ago = random.randint(0, days_span)

        if days_ago == 0:
            minutes_ago = random.randint(2, max(5, now.hour * 60 + now.minute))
            timestamp = now - timedelta(minutes=minutes_ago)
            hour = timestamp.hour
        else:
            hour = random.randint(0, 23)
            minute = random.randint(0, 59)
            second = random.randint(0, 59)
            timestamp = (now - timedelta(days=days_ago)).replace(hour=hour, minute=minute, second=second, microsecond=0)

        if 19 <= hour <= 22:
            method = random.choices(PAYMENT_METHODS, weights=[0.60, 0.18, 0.10, 0.08, 0.04])[0]
        else:
            method = random.choices(PAYMENT_METHODS, weights=[0.42, 0.26, 0.15, 0.12, 0.05])[0]

        bank = random.choices(BANKS, weights=[0.30, 0.25, 0.25, 0.12, 0.08])[0]

        if 19 <= hour <= 22 and method == "UPI":
            reason = random.choices(FAILURE_REASONS, weights=[0.38, 0.15, 0.22, 0.15, 0.05, 0.01, 0.02, 0.02])[0]
        else:
            reason = random.choices(FAILURE_REASONS, weights=[0.20, 0.26, 0.23, 0.11, 0.08, 0.04, 0.04, 0.04])[0]

        amount = round(random.choice([
            random.uniform(499, 4999),
            random.uniform(5000, 24999),
            random.uniform(25000, 84999),
            random.uniform(85000, 245000)
        ]), 2)

        failure_code = failure_code_map.get(reason, "ERR-99")
        status = random.choices(["FAILED", "RECOVERED", "SUCCESS", "PENDING", "LOST"], weights=[0.54, 0.26, 0.10, 0.06, 0.04])[0]

        base_prob = 88.0 if reason in ["Bank Timeout", "Network Error"] else 76.0 if reason == "Bank Decline" else 58.0 if reason in ["Payment Gateway Error", "Authentication Failed"] else 35.0
        prob = round(max(12.0, min(97.0, base_prob + (cust.success_rate - 80.0) * 0.25 + random.uniform(-4.0, 4.0))), 1)
        amount_factor = min(100.0, (amount / 100000.0) * 100.0)
        score = round(max(15.0, min(99.0, (prob * 0.45) + (amount_factor * 0.35) + (cust.success_rate * 0.20))), 1)
        priority = "High" if score >= 82.0 else "Medium" if score >= 62.0 else "Low"
        rec_action = _build_recommended_action(reason, prob, amount, priority)

        txn_uuid = uuid.uuid4()
        txn_id_str = f"TXN-{next_num + i}"
        while txn_id_str in existing_ids:
            next_num += 1
            txn_id_str = f"TXN-{next_num + i}"
        existing_ids.add(txn_id_str)

        retry_cnt = 0
        recovered_dt = None
        if status == "RECOVERED":
            retry_cnt = random.randint(1, 3)
            recovered_dt = min(now, timestamp + timedelta(hours=random.randint(1, 8)))

        transactions_dicts.append({
            "id": txn_uuid,
            "transaction_id": txn_id_str,
            "customer_id": cust.id,
            "amount": amount,
            "currency": "INR",
            "payment_method": method,
            "bank_name": bank,
            "transaction_timestamp": timestamp,
            "transaction_hour": hour,
            "failure_reason": reason,
            "failure_code": failure_code,
            "status": status,
            "recovery_probability": prob,
            "priority_score": score,
            "priority_level": priority,
            "recommended_action": rec_action,
            "retry_count": retry_cnt,
            "recovered_at": recovered_dt
        })

        predictions_dicts.append({
            "id": uuid.uuid4(),
            "transaction_id": txn_uuid,
            "model_version": "GradientBoostingClassifier-v2.0",
            "recovery_probability": prob,
            "priority_score": score,
            "priority_level": priority,
            "recommended_action": rec_action,
            "predicted_at": timestamp
        })

    # Insert in batches of 200 to prevent PgBouncer / network timeouts on large seeds
    batch_size = 200
    for start in range(0, len(transactions_dicts), batch_size):
        db.bulk_insert_mappings(Transaction, transactions_dicts[start:start + batch_size])
        db.bulk_insert_mappings(RecoveryPrediction, predictions_dicts[start:start + batch_size])
        db.commit()
    return len(transactions_dicts)

def seed_admin_demo_data(db: Session, force: bool = False, target_count: int = 1200):
    shifted = _refresh_stale_timestamps(db, owner_email="admin@recoverai.io")
    if shifted > 0:
        print(f"Refreshed timestamps for {shifted} aged admin demo transactions to current dates.")

    existing_admin_txns = (
        db.query(Transaction)
        .join(Customer)
        .filter(Customer.phone == "admin@recoverai.io")
        .count()
    )
    if existing_admin_txns >= target_count and not force:
        print(f"Admin demo data already populated with {existing_admin_txns} fresh transactions.")
        return 0

    needed = target_count if force else max(0, target_count - existing_admin_txns)
    if needed <= 0:
        return 0

    print(f"Seeding {needed} realistic fresh admin demo transaction records (target total: {target_count})...")
    inserted = generate_sample_transactions_batch(db, count=needed, owner_email="admin@recoverai.io", days_span=30)
    print(f"Successfully seeded {inserted} fresh transactions for admin demo account!")
    return inserted

def seed_database_if_empty(db: Session):
    seed_admin_demo_data(db)
