"""Provision an evaluator account without committing or echoing its password."""
import argparse
import getpass
from press import service,store

parser = argparse.ArgumentParser()
parser.add_argument("role",choices=["admin","customer"])
parser.add_argument("email")
parser.add_argument("name")
args = parser.parse_args()
if not store.URL or not store.KEY:
    parser.error("Set SUPABASE_URL and SUPABASE_SECRET_KEY first.")
service.register(dict(email=args.email,name=args.name,password=getpass.getpass()),args.role)
print("Account created:",args.email)
