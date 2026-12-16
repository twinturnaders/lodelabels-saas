import sys, os, uuid

from app.models.auth import hash_password

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from app.db import SessionLocal, Base, engine
from app.models.user import User


# Ensure the table exists
Base.metadata.create_all(bind=engine)

db = SessionLocal()
email = "you@lodelabels.org"  # <-- CHANGE THIS
password = "YourStrongPassword123!"  # <-- CHANGE THIS

if not db.query(User).filter(User.email == email).first():
    user = User(
        id=str(uuid.uuid4()),
        email=email,
        password_hash=hash_password(password)
    )
    db.add(user)
    db.commit()
    print(f"✅ Admin user {email} created successfully!")
else:
    print("ℹ️ User already exists.")
db.close()