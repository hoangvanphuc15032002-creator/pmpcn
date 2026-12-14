import re
from src.integrations.dahua_client import DahuaClient


def test_parse_cgi_response_key_values():
    raw_text = """
    deviceType=DHI-NVR4216-4KS2
    hardwareVersion=1.00
    serialNumber=4K0420PAZ00001
    appBuildDate=2024-01-15
    """
    parsed = DahuaClient.parse_cgi_response(raw_text)
    assert parsed["deviceType"] == "DHI-NVR4216-4KS2"
    assert parsed["serialNumber"] == "4K0420PAZ00001"
    assert parsed["hardwareVersion"] == "1.00"


def test_parse_storage_response_table_format():
    raw_storage = """
    table.StorageDeviceAllInfo[0].Detail[0].Path=/dev/sda
    table.StorageDeviceAllInfo[0].Detail[0].Type=HDD
    table.StorageDeviceAllInfo[0].Detail[0].State=Normal
    table.StorageDeviceAllInfo[0].Detail[0].IsError=false
    table.StorageDeviceAllInfo[0].Detail[0].TotalBytes=4000787030016
    table.StorageDeviceAllInfo[0].Detail[0].UsedBytes=2000000000000
    table.StorageDeviceAllInfo[0].Detail[1].Path=/dev/sdb
    table.StorageDeviceAllInfo[0].Detail[1].Type=HDD
    table.StorageDeviceAllInfo[0].Detail[1].State=Error
    table.StorageDeviceAllInfo[0].Detail[1].IsError=true
    table.StorageDeviceAllInfo[0].Detail[1].TotalBytes=4000787030016
    table.StorageDeviceAllInfo[0].Detail[1].UsedBytes=0
    """
    client = DahuaClient(ip="192.168.1.100")
    drives = client._parse_storage_response(raw_storage)
    assert len(drives) == 2

    drive0 = next(d for d in drives if d["detail_index"] == 0)
    assert drive0["state"] == "Normal"
    assert drive0["is_error"] is False
    assert drive0["total_bytes"] == 4000787030016

    drive1 = next(d for d in drives if d["detail_index"] == 1)
    assert drive1["state"] == "Error"
    assert drive1["is_error"] is True


def test_parse_storage_response_list_detail_format():
    """Test standard Dahua NVR format starting with list[0].Detail[0]..."""
    raw_storage = """
    list[0].Detail[0].Capacity=3815447
    list[0].Detail[0].IsError=false
    list[0].Detail[0].Path=/dev/sda
    list[0].Detail[0].Pointer=27023434
    list[0].Detail[0].State=Normal
    list[0].Detail[0].TotalBytes=4000787030016
    list[0].Detail[0].Type=ReadWrite
    list[0].Detail[0].UsedBytes=2500000000000
    list[0].Detail[1].Capacity=3815447
    list[0].Detail[1].IsError=false
    list[0].Detail[1].Path=/dev/sdb
    list[0].Detail[1].State=Normal
    list[0].Detail[1].TotalBytes=4000787030016
    list[0].Detail[1].UsedBytes=1500000000000
    """
    client = DahuaClient(ip="192.168.1.100")
    drives = client._parse_storage_response(raw_storage)
    assert len(drives) == 2
    paths = {d["path"] for d in drives}
    assert "/dev/sda" in paths
    assert "/dev/sdb" in paths
    assert all(d["state"] == "Normal" for d in drives)
    assert all(d["is_error"] is False for d in drives)
    assert all(d["total_bytes"] == 4000787030016 for d in drives)


def test_parse_storage_response_port_info():
    """Test factory.getPortInfo format."""
    raw = """
    info.Total=2
    info.Plug=2
    info.Mask=3
    info.Bad=0
    """
    client = DahuaClient(ip="192.168.1.100")
    drives = client._parse_storage_response(raw)
    assert len(drives) == 2
    assert drives[0]["is_error"] is False
    assert drives[1]["is_error"] is False


def test_parse_storage_response_collect():
    """Test factory.getCollect format."""
    raw = """
    list[0]="/dev/sda"
    list[1]="/dev/sdb"
    """
    client = DahuaClient(ip="192.168.1.100")
    drives = client._parse_storage_response(raw)
    assert len(drives) == 2
    paths = [d["path"] for d in drives]
    assert "/dev/sda" in paths
    assert "/dev/sdb" in paths


def test_parse_storage_response_json():
    """Test JSON format returned by newer Dahua firmware."""
    raw = """
    {
        "result": {
            "list": [
                {
                    "Path": "/dev/sda",
                    "State": "Normal",
                    "TotalBytes": 4000787030016,
                    "UsedBytes": 1500000000000,
                    "IsError": false
                }
            ]
        }
    }
    """
    client = DahuaClient(ip="192.168.1.100")
    drives = client._parse_storage_response(raw)
    assert len(drives) == 1
    assert drives[0]["path"] == "/dev/sda"
    assert drives[0]["state"] == "Normal"
    assert drives[0]["total_bytes"] == 4000787030016


def test_parse_video_loss_response():
    raw_loss = """
    table.LossDetect[0]=false
    table.LossDetect[1]=true
    table.LossDetect[2]=false
    table.LossDetect[3]=true
    """
    data = DahuaClient.parse_cgi_response(raw_loss)
    offline_channels = []
    found_channels = []
    pattern = re.compile(r"table\.LossDetect\[(\d+)\]")
    for key, val in data.items():
        match = pattern.match(key)
        if match:
            ch_idx = int(match.group(1)) + 1
            found_channels.append(ch_idx)
            if val.lower() in ("true", "1"):
                offline_channels.append(ch_idx)

    assert max(found_channels) == 4
    assert sorted(offline_channels) == [2, 4]
