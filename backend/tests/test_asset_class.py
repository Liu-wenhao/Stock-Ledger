import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from decimal import Decimal

from app.models.entities import SymbolMeta
from app.services.ledger import _asset_class, split_open_book


class AssetClassTest(unittest.TestCase):
    def test_missing_or_unknown_stays_stock(self):
        self.assertEqual(_asset_class(None), "stock")
        self.assertEqual(_asset_class(SymbolMeta(symbol="AAA", yahoo_symbol="AAA", asset_class="fund")), "stock")

    def test_new_symbol_defaults_to_stock_and_can_become_a_bond(self):
        engine = create_engine("sqlite://")
        SymbolMeta.__table__.create(engine)
        db = sessionmaker(bind=engine)()
        db.add(SymbolMeta(symbol="SSE:511010", yahoo_symbol="511010"))
        db.commit()
        row = db.query(SymbolMeta).one()
        self.assertEqual(row.asset_class, "stock")
        row.asset_class = "bond"
        db.commit()
        self.assertEqual(db.query(SymbolMeta).one().asset_class, "bond")
        self.assertEqual(_asset_class(row), "bond")

    def test_open_bonds_stay_out_of_the_portfolio_book(self):
        book = split_open_book(
            [
                {"closed": False, "asset_class": "stock", "market_value": Decimal("100"), "total_pnl": Decimal("10")},
                {"closed": False, "asset_class": "bond", "market_value": Decimal("40"), "total_pnl": Decimal("1")},
                {"closed": True, "asset_class": "bond", "market_value": Decimal("0"), "total_pnl": Decimal("5")},
            ]
        )
        self.assertEqual(book["stock_value"], Decimal("100"))
        self.assertEqual(book["stock_pnl"], Decimal("10"))
        self.assertEqual(book["bond_value"], Decimal("40"))
        self.assertEqual(book["bond_pnl"], Decimal("1"))


if __name__ == "__main__":
    unittest.main()
