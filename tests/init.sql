-- Initialize test database with pg_stat_statements
-- This script runs automatically when the container starts

-- Create pg_stat_statements extension
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;

-- Grant permissions to test user
GRANT SELECT ON pg_stat_statements TO pgguard_test;

-- Create some test tables for table/index stats
CREATE TABLE IF NOT EXISTS test_users (
    id SERIAL PRIMARY KEY,
    username VARCHAR(100) NOT NULL,
    email VARCHAR(255) NOT NULL,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS test_orders (
    id SERIAL PRIMARY KEY,
    user_id INTEGER REFERENCES test_users(id),
    total_amount DECIMAL(10, 2),
    status VARCHAR(50),
    created_at TIMESTAMP DEFAULT NOW()
);

-- Create some indexes
CREATE INDEX IF NOT EXISTS idx_test_users_email ON test_users(email);
CREATE INDEX IF NOT EXISTS idx_test_orders_user_id ON test_orders(user_id);
CREATE INDEX IF NOT EXISTS idx_test_orders_status ON test_orders(status);

-- Insert some sample data to generate stats
INSERT INTO test_users (username, email) 
SELECT 
    'user_' || i,
    'user_' || i || '@example.com'
FROM generate_series(1, 100) AS i
ON CONFLICT DO NOTHING;

INSERT INTO test_orders (user_id, total_amount, status)
SELECT 
    (i % 100) + 1,
    (random() * 1000)::decimal(10,2),
    CASE (i % 4) 
        WHEN 0 THEN 'pending'
        WHEN 1 THEN 'processing'
        WHEN 2 THEN 'shipped'
        ELSE 'delivered'
    END
FROM generate_series(1, 500) AS i
ON CONFLICT DO NOTHING;

-- Run some queries to populate pg_stat_statements
SELECT COUNT(*) FROM test_users;
SELECT COUNT(*) FROM test_orders;
SELECT u.username, COUNT(o.id) as order_count 
FROM test_users u 
LEFT JOIN test_orders o ON u.id = o.user_id 
GROUP BY u.username 
LIMIT 10;
SELECT * FROM test_orders WHERE status = 'pending' LIMIT 5;
SELECT AVG(total_amount) FROM test_orders;

-- Analyze tables for better stats
ANALYZE test_users;
ANALYZE test_orders;
