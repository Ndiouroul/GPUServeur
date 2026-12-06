"""Restauration manuelle d'une archive de sauvegarde Cons (readme_cons §26, procédure de reprise).

    python -m <paquet>.socle.restore verify <archive.cbk>
    python -m <paquet>.socle.restore sql <archive.sql.cbk> | psql -X -v ON_ERROR_STOP=1 -d <base_cible>
    python -m <paquet>.socle.restore files <archive.files.cbk> <dossier_cible_vide>

La clé est lue dans BACKUP_ENCRYPTION_KEY. Restaurer d'abord dans une base vide (jamais par-dessus une base en
service), contrôler, puis basculer.
"""
import os
import sys
import tarfile

from . import backup


def main(argv=None):
    args = list(argv if argv is not None else sys.argv[1:])
    if len(args) < 2 or args[0] not in ("verify", "sql", "files"):
        print(__doc__, file=sys.stderr)
        return 2
    key, path = backup.load_key(), args[1]
    try:
        if args[0] == "verify":
            info = backup.verify_sql(path, key) if path.endswith(".sql.cbk") else backup.verify_files(path, key)
            print(f"Archive valide : {info}", file=sys.stderr)
        elif args[0] == "sql":
            out = sys.stdout.buffer
            for chunk in backup.decompressed(path, key):
                out.write(chunk)
            out.flush()
        else:
            if len(args) < 3:
                print("Dossier cible requis.", file=sys.stderr)
                return 2
            target = os.path.abspath(args[2])
            os.makedirs(target, exist_ok=True)
            if os.listdir(target):
                print("Le dossier cible doit être vide.", file=sys.stderr)
                return 2
            import io

            class _S(io.RawIOBase):
                def __init__(self, gen):
                    self.gen, self.buf = gen, b""

                def readable(self):
                    return True

                def readinto(self, b):
                    while not self.buf:
                        try:
                            self.buf = next(self.gen)
                        except StopIteration:
                            return 0
                    n = min(len(b), len(self.buf))
                    b[:n], self.buf = self.buf[:n], self.buf[n:]
                    return n

            with tarfile.open(fileobj=io.BufferedReader(_S(backup.decompressed(path, key))), mode="r|") as tar:
                tar.extractall(target, filter="data")  # refuse chemins absolus, « .. » et liens sortants
            print(f"Fichiers restaurés dans {target}", file=sys.stderr)
    except backup.BackupError as exc:
        print(f"Échec : {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
