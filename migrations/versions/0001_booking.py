from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE TABLE reservations (
    id text PRIMARY KEY, bike_id text NOT NULL, tenant_id text NOT NULL, renter_id text NOT NULL,
    actor_id text NOT NULL, idem_key text NOT NULL, fingerprint text NOT NULL,
    start_at timestamptz NOT NULL, end_at timestamptz NOT NULL, expires_at timestamptz,
    status text NOT NULL CHECK (status IN ('pending','confirmed','picked_up','returned','cancelled','expired')),
    payment_method text NOT NULL CHECK (payment_method IN ('cash','khqr','merchant_link')),
    payment_reference text, rental_minor bigint NOT NULL, deposit_minor bigint NOT NULL,
    currency text NOT NULL, snapshot jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(actor_id,idem_key), UNIQUE(payment_reference), CHECK (end_at>start_at)
);
CREATE INDEX reservations_tenant ON reservations(tenant_id,start_at);
CREATE INDEX reservations_renter ON reservations(renter_id,start_at);
CREATE INDEX reservations_expiry ON reservations(bike_id,expires_at) WHERE status='pending';
CREATE TABLE calendar (
    id text PRIMARY KEY, bike_id text NOT NULL, tenant_id text NOT NULL,
    start_at timestamptz NOT NULL, end_at timestamptz NOT NULL,
    kind text NOT NULL CHECK (kind IN ('rental','maintenance')), active boolean NOT NULL DEFAULT true,
    reason text, idem_key text, UNIQUE (bike_id,idem_key),
    CHECK (end_at>start_at),
    EXCLUDE USING gist (bike_id WITH =, tstzrange(start_at,end_at,'[)') WITH &&) WHERE (active)
);
CREATE TABLE inspections (
    booking_id text REFERENCES reservations(id), stage text CHECK (stage IN ('pickup','return')),
    actor_id text NOT NULL, evidence jsonb NOT NULL, saved_at timestamptz NOT NULL DEFAULT now(),
    acknowledgment text NOT NULL DEFAULT 'missing', acknowledgment_at timestamptz,
    resolution text, PRIMARY KEY(booking_id,stage)
);
CREATE TABLE audit (
    id text PRIMARY KEY, resource_id text NOT NULL, actor_id text NOT NULL, operation text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}', request_id text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE outbox (
    id text PRIMARY KEY, type text NOT NULL, payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(), published_at timestamptz,
    attempts integer NOT NULL DEFAULT 0, next_attempt_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX outbox_waiting ON outbox(next_attempt_at,created_at) WHERE published_at IS NULL;
CREATE TABLE delivery (
    event_id text PRIMARY KEY, state text NOT NULL CHECK (state IN ('sent','skipped','sending','ambiguous')),
    updated_at timestamptz NOT NULL DEFAULT now()
);
    """)


def downgrade():
    op.execute(
        "DROP TABLE delivery, outbox, audit, inspections, calendar, reservations"
    )
