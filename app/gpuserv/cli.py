"""Commandes d'exploitation : flask --app wsgi:app ygpu <commande>."""
import click
from flask.cli import AppGroup

from .db import Session


def register_cli(app):
    group = AppGroup("ygpu", help="Exploitation de Y-GPU Server.")

    @group.command("init")
    def init():
        """Crée le schéma, le compte administrateur et les applications initiales."""
        from . import initialize
        initialize(app)
        click.echo("Initialisation terminée.")

    @group.command("hash-password")
    @click.password_option()
    def hash_password(password):
        """Calcule ADMIN_PASSWORD_HASH (le mot de passe n'est ni affiché ni stocké en clair)."""
        from werkzeug.security import generate_password_hash
        from .services.admin_auth import validate_password
        validate_password(password)
        click.echo(generate_password_hash(password))

    @group.command("app-key")
    @click.argument("code")
    def app_key(code):
        """Génère une nouvelle clé technique pour une application (affichée une seule fois)."""
        from .services import apps
        a = apps.by_code(code)
        if not a:
            raise click.ClickException("Application inconnue.")
        _, raw = apps.create_key(a, "Clé générée en ligne de commande")
        Session.commit()
        click.echo(raw)

    @group.command("cons-plan")
    def cons_plan():
        """Applique le plan des modèles Cons (téléchargements, instances, droits) et affiche son état."""
        from .services import provision
        click.echo(provision.ensure() or "Rien à faire.")
        Session.commit()
        for r in provision.status()["rows"]:
            inst = r["instance"]
            click.echo(f"- {r['label']} : modèle {r['model'].status if r['model'] else 'absent'}"
                       + (f", instance {inst.status}" + (f" ({inst.last_error[:90]})" if inst.last_error else "")
                          if inst else ""))

    @group.command("backup")
    def backup():
        """Lance une sauvegarde immédiate des bases."""
        from .services import backups
        for b in backups.run():
            click.echo(f"{b.kind}: {b.status} {b.key} {b.sha256}")

    @group.command("backup-fetch")
    @click.argument("backup_id")
    @click.argument("dest")
    def backup_fetch(backup_id, dest):
        """Copie une sauvegarde vérifiée vers un fichier local (restauration manuelle)."""
        from .models import Backup
        from .services import storage
        b = Session.get(Backup, backup_id)
        if not b or b.status != "completed" or b.deleted_at:
            raise click.ClickException("Sauvegarde indisponible.")
        storage.get_file(b.key, dest)
        if storage.sha256_file(dest) != b.sha256:
            raise click.ClickException("Empreinte incorrecte : archive altérée.")
        click.echo(f"{dest} ({b.size_bytes} octets, empreinte vérifiée)")

    app.cli.add_command(group)
