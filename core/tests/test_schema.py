from themis_core.schema import (
    SchemaColumn,
    SchemaSnapshot,
    SchemaView,
    render_full_ddl,
    schema_fingerprint,
)


def _snapshot(comment: str | None = "Curated orders") -> SchemaSnapshot:
    return SchemaSnapshot(
        views=(
            SchemaView(
                name="orders",
                comment=comment,
                columns=(
                    SchemaColumn(
                        name="order_id",
                        data_type="bigint",
                        not_null=True,
                        comment=None,
                    ),
                    SchemaColumn(
                        name="stat_cd",
                        data_type="character(1)",
                        not_null=True,
                        comment="P=pending, S=shipped, C=completed, X=cancelled.",
                    ),
                ),
            ),
            SchemaView(
                name="products",
                comment=None,
                columns=(
                    SchemaColumn(
                        name="product_id",
                        data_type="integer",
                        not_null=True,
                        comment=None,
                    ),
                ),
            ),
        )
    )


def test_render_full_ddl_contains_views_columns_types_and_comments() -> None:
    ddl = render_full_ddl(_snapshot())

    assert "CREATE VIEW analytics.orders (" in ddl
    assert "order_id bigint NOT NULL," in ddl
    assert "stat_cd character(1) NOT NULL  -- P=pending" in ddl
    assert "CREATE VIEW analytics.products (" in ddl
    assert "-- analytics.orders: Curated orders" in ddl
    assert "-- analytics.products" in ddl


def test_render_is_deterministic_and_fingerprint_tracks_content() -> None:
    first = render_full_ddl(_snapshot())
    second = render_full_ddl(_snapshot())

    assert first == second
    assert schema_fingerprint(_snapshot()) == schema_fingerprint(_snapshot())
    assert schema_fingerprint(_snapshot("different")) != schema_fingerprint(_snapshot())


def test_render_handles_empty_snapshot() -> None:
    ddl = render_full_ddl(SchemaSnapshot(views=()))

    assert "full DDL" in ddl
    assert "CREATE VIEW analytics." not in ddl
