<?php
header("Access-Control-Allow-Origin: *");
header("Access-Control-Allow-Methods: GET, POST, OPTIONS");
header("Access-Control-Allow-Headers: Content-Type, Authorization, X-OMA-Client, X-OMA-User, X-OMA-Token, X-OMA-Role, Range");
header("Access-Control-Expose-Headers: Content-Range, Accept-Ranges, Content-Disposition, X-Package-SHA256, X-Payload-SHA256");

if ($_SERVER['REQUEST_METHOD'] === 'OPTIONS') {
    http_response_code(204);
    exit;
}

if (!in_array($_SERVER['REQUEST_METHOD'], array('GET', 'POST'), true)) {
    http_response_code(405);
    header("Content-Type: application/json; charset=utf-8");
    echo json_encode(array("error" => "Method not allowed", "code" => "METHOD_NOT_ALLOWED"));
    exit;
}

$endpoint = isset($_GET['__ep']) ? (string)$_GET['__ep'] : '/api/overview';

// Strict anti-SSRF / anti-path-traversal validation: must target /api/... cleanly
if (
    strpos($endpoint, '/api/') !== 0 ||
    strpos($endpoint, '..') !== false ||
    strpos($endpoint, '//') !== false ||
    preg_match('/[\r\n\0]/', $endpoint) ||
    !preg_match('#^/api/[A-Za-z0-9_./-]+(\?[A-Za-z0-9_=&.%+-]*)?$#', $endpoint)
) {
    http_response_code(400);
    header("Content-Type: application/json; charset=utf-8");
    echo json_encode(array("error" => "Invalid API endpoint path.", "code" => "INVALID_PROXY_ENDPOINT"));
    exit;
}

$params = $_GET;
unset($params['__ep']);
$qs = http_build_query($params);
$target = "https://brody.taila67f13.ts.net" . $endpoint . ($qs ? (strpos($endpoint, '?') !== false ? '&' : '?') . $qs : '');

$ch = curl_init($target);
curl_setopt($ch, CURLOPT_RETURNTRANSFER, true);
curl_setopt($ch, CURLOPT_FOLLOWLOCATION, false);
curl_setopt($ch, CURLOPT_TIMEOUT, 60);
curl_setopt($ch, CURLOPT_SSL_VERIFYPEER, true);
curl_setopt($ch, CURLOPT_SSL_VERIFYHOST, 2);
curl_setopt($ch, CURLOPT_HEADER, true);

$headers = array();
if (isset($_SERVER['HTTP_AUTHORIZATION'])) {
    $headers[] = 'Authorization: ' . $_SERVER['HTTP_AUTHORIZATION'];
} elseif (isset($_SERVER['REDIRECT_HTTP_AUTHORIZATION'])) {
    $headers[] = 'Authorization: ' . $_SERVER['REDIRECT_HTTP_AUTHORIZATION'];
}
if (isset($_SERVER['HTTP_X_OMA_CLIENT'])) {
    $headers[] = 'X-OMA-Client: ' . $_SERVER['HTTP_X_OMA_CLIENT'];
}
if (isset($_SERVER['HTTP_X_OMA_USER'])) {
    $headers[] = 'X-OMA-User: ' . $_SERVER['HTTP_X_OMA_USER'];
}
if (isset($_SERVER['HTTP_X_OMA_TOKEN'])) {
    $headers[] = 'X-OMA-Token: ' . $_SERVER['HTTP_X_OMA_TOKEN'];
    if (!isset($_SERVER['HTTP_AUTHORIZATION']) && !isset($_SERVER['REDIRECT_HTTP_AUTHORIZATION'])) {
        $headers[] = 'Authorization: Bearer ' . $_SERVER['HTTP_X_OMA_TOKEN'];
    }
}
if (isset($_SERVER['HTTP_RANGE'])) {
    $headers[] = 'Range: ' . $_SERVER['HTTP_RANGE'];
}

if ($_SERVER['REQUEST_METHOD'] === 'POST') {
    $raw = file_get_contents('php://input');
    curl_setopt($ch, CURLOPT_POST, true);
    curl_setopt($ch, CURLOPT_POSTFIELDS, $raw);
    $incomingType = '';
    if (!empty($_SERVER['CONTENT_TYPE'])) {
        $incomingType = $_SERVER['CONTENT_TYPE'];
    } elseif (!empty($_SERVER['HTTP_CONTENT_TYPE'])) {
        $incomingType = $_SERVER['HTTP_CONTENT_TYPE'];
    }
    if (!$incomingType) {
        $incomingType = (strpos($endpoint, '/api/media') === 0) ? 'application/octet-stream' : 'application/json';
    }
    $headers[] = 'Content-Type: ' . $incomingType;
}

if (!empty($headers)) {
    curl_setopt($ch, CURLOPT_HTTPHEADER, $headers);
}

$response = curl_exec($ch);
$code = curl_getinfo($ch, CURLINFO_HTTP_CODE);
$header_size = curl_getinfo($ch, CURLINFO_HEADER_SIZE);
$contentType = curl_getinfo($ch, CURLINFO_CONTENT_TYPE);
curl_close($ch);

if ($response === false || $code === 0) {
    http_response_code(502);
    header("Content-Type: application/json; charset=utf-8");
    echo json_encode(array("error" => "Brody backend unreachable", "code" => "UPSTREAM_UNAVAILABLE"));
    exit;
}

$header_text = substr($response, 0, $header_size);
$body = substr($response, $header_size);

http_response_code($code);
if ($contentType) {
    header("Content-Type: " . $contentType);
} else {
    header("Content-Type: application/json; charset=utf-8");
}

// Forward binary/range/integrity upstream headers
$passthrough = array(
    'accept-ranges',
    'content-range',
    'content-disposition',
    'cache-control',
    'x-package-sha256',
    'x-payload-sha256'
);
foreach (preg_split('/\r\n|\n|\r/', $header_text) as $hdrLine) {
    $sep = strpos($hdrLine, ':');
    if ($sep !== false) {
        $hName = strtolower(trim(substr($hdrLine, 0, $sep)));
        if (in_array($hName, $passthrough, true)) {
            header(trim($hdrLine));
        }
    }
}

echo $body;
