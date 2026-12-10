"""Create a NEW private secret directory. Prints names, never secret values."""
import os
from pathlib import Path
import secrets
import subprocess
import sys

def create(target):
    target=Path(target).absolute();target.mkdir(mode=0o700,parents=True,exist_ok=False)
    if os.name=='nt':
        user=subprocess.check_output(['whoami','/user','/fo','csv','/nh'],text=True).strip().split(',')[-1].strip('"')
        subprocess.run(['icacls',str(target),'/inheritance:r','/grant:r','*'+user+':(OI)(CI)F','SYSTEM:(OI)(CI)F'],check=True,stdout=subprocess.DEVNULL)
    for name in ('db_admin_password','db_owner_password','db_app_password','jwt_secret','dashscope_key','deepseek_key'):
        # File-backed local Compose secrets retain host modes. Different
        # container service UIDs must be able to read their individual mounts.
        # Confidentiality on the host is enforced by the 0700 directory / DACL;
        # only explicitly mapped services see each read-only file mount.
        fd=os.open(target/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o644)
        with os.fdopen(fd,'w') as file:file.write(secrets.token_hex(32) if name not in ('dashscope_key','deepseek_key') else '')
    print('Created private runtime secret files; provider keys are EMPTY and models disabled.')

if __name__=='__main__':create(sys.argv[1])
