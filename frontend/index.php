<?php
declare(strict_types=1);

header('Content-Type: text/html; charset=utf-8');
header('Cache-Control: no-store, no-cache, must-revalidate, max-age=0');
header('Pragma: no-cache');
header('Expires: 0');
header('X-OMA-Shell: brand-v1-nocache');

$html = __DIR__ . '/index.html';
if (is_file($html)) {
    readfile($html);
} else {
    http_response_code(500);
    echo 'OMA frontend shell missing.';
}
