import sys,os,ssl,hashlib,subprocess,socket,json
from pathlib import Path
from unittest.mock import patch
base=Path.cwd()
sys.path.insert(0,str(base/"main/components/hk_rollup_shared/shared_data"))
import fupan_tls as ca
pem=subprocess.check_output(["security","find-certificate","-c","Certum Trusted Root CA","-p","/System/Library/Keychains/SystemRootCertificates.keychain"]).decode()
assert ssl.PEM_cert_to_DER_cert(pem)==ssl.PEM_cert_to_DER_cert(ca.ROOT)
ctx=ca.context()
assert ctx.verify_mode==ssl.CERT_REQUIRED and ctx.check_hostname and not ctx.verify_flags&ssl.VERIFY_X509_PARTIAL_CHAIN
with patch.object(ca,'ISSUER',ca.ROOT):
    try:ca.context()
    except ValueError as e:assert str(e)=="FUPAN_CA_DIGEST"
    else:raise AssertionError()
with socket.create_connection(("duanxianxia.com",443),timeout=10) as conn:
    with ctx.wrap_socket(conn,server_hostname="duanxianxia.com") as tls:
        pins=[hashlib.sha256(cert).hexdigest() for cert in tls.get_verified_chain()]
        assert pins[-2:]==[hashlib.sha256(ssl.PEM_cert_to_DER_cert(p)).hexdigest() for p in (ca.ISSUER,ca.ROOT)]
        print("PASS",tls.version(),"hostname+full chain; tamper denied; verified DER",pins)
