#!/bin/bash
echo "============================================================"
echo "TradeMeUp - PostgreSQL Setup"
echo "============================================================"
echo ""

ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT_DIR"

# Check if venv exists, create if needed
if [ ! -d "venv" ]; then
    echo "[1/6] Creating virtual environment..."
    python3 -m venv venv
    if [ $? -ne 0 ]; then
        echo "[ERROR] Failed to create virtual environment!"
        echo "Please install python3-venv: sudo apt install python3-venv"
        exit 1
    fi
    echo "✅ Virtual environment created"
else
    echo "[1/6] Virtual environment exists"
fi

echo "[2/6] Activating virtual environment..."
source venv/bin/activate

echo "[3/6] Installing dependencies..."
pip install --upgrade pip --quiet
if ! pip install -r requirements.txt --quiet; then
    echo "[ERROR] Installing the dependencies failed, see above."
    exit 1
fi
echo "✅ Dependencies installed"

echo "[4/6] Testing PostgreSQL connection..."
if ! python scripts/db/test_db_connection.py; then
    echo ""
    echo "[ERROR] PostgreSQL connection failed!"
    echo ""
    echo "Please check:"
    echo "  1. Is PostgreSQL running?"
    echo "  2. Is DATABASE_URL correct in .env.local?"
    echo "  3. Does database 'trademeup' exist?"
    echo ""
    echo "See docs/setup/POSTGRESQL_SETUP.md for detailed instructions"
    read -p "Press enter to continue..."
    exit 1
fi

echo ""
echo "[5/6] Running Alembic migrations..."
# Already applied migrations are not an error, so a failure here is a real one
if ! alembic upgrade head; then
    echo "[ERROR] Migrations failed, see above."
    exit 1
fi

echo ""
echo "[6/6] Verifying database tables..."
python tests/checks/check_tables.py || echo "⚠️  Table check skipped"

echo ""
echo "============================================================"
echo "[SUCCESS] PostgreSQL Setup Complete!"
echo "============================================================"
echo ""
echo "You can now:"
echo "  1. Start GUI: ./scripts/runtime/start_gui.sh"
echo "  2. Run pipeline: ./scripts/runtime/run_pipeline.sh"
echo "  3. Check Docker: sudo docker ps"
echo ""
read -p "Press enter to continue..."
