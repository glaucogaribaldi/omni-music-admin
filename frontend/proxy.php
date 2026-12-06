<?php
header("Content-Type: application/json; charset=utf-8");
header("Access-Control-Allow-Origin: *");
header("Access-Control-Allow-Methods: GET, POST, OPTIONS");
header("Access-Control-Allow-Headers: Content-Type, Authorization, X-OMA-Client, X-OMA-User, X-OMA-Token");

if ($_SERVER['REQUEST_METHOD'] === 'OPTIONS') {
    http_response_code(204);
    exit;
}

$endpoint = isset($_GET['__ep']) ? $_GET['__ep'] : '/api/overview';
$params = $_GET;
unset($params['__ep']);
$qs = http_build_query($params);
$target = "https://brody.taila67f13.ts.net" . $endpoint . ($qs ? (strpos($endpoint, '?') !== false ? '&' : '?') . $qs : '');

$ch = curl_init($target);
curl_setopt($ch, CURLOPT_RETURNTRANSFER, true);
curl_setopt($ch, CURLOPT_FOLLOWLOCATION, true);
curl_setopt($ch, CURLOPT_TIMEOUT, 20);
curl_setopt($ch, CURLOPT_SSL_VERIFYPEER, false);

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

if ($_SERVER['REQUEST_METHOD'] === 'POST') {
    $raw = file_get_contents('php://input');
    curl_setopt($ch, CURLOPT_POST, true);
    curl_setopt($ch, CURLOPT_POSTFIELDS, $raw);
    $headers[] = 'Content-Type: application/json';
}

if (!empty($headers)) {
    curl_setopt($ch, CURLOPT_HTTPHEADER, $headers);
}

$resp = curl_exec($ch);
$code = curl_getinfo($ch, CURLINFO_HTTP_CODE);
curl_close($ch);

if ($resp === false || $code === 0) {
    http_response_code(502);
    echo json_encode(array("error" => "Brody backend unreachable"));
    exit;
}

http_response_code($code);
echo $resp;
