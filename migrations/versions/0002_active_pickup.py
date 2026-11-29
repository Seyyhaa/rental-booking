from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE UNIQUE INDEX reservations_active_pickup ON reservations (bike_id)
        WHERE status='picked_up'
    """)


def downgrade():
    op.execute("DROP INDEX reservations_active_pickup")
