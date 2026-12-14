-- Runs once, the first time the docker-compose database volume is created.
-- Creates a separate database for the automated tests.
CREATE DATABASE gitpilot_test;
