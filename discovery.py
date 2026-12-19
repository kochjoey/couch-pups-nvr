"""On-demand WS-Discovery, restricted to the camera LAN."""
import ipaddress, socket, time, urllib.parse, uuid
from xml.etree import ElementTree as ET

GROUP=('239.255.255.250',3702)
REPLY_PORT=39702
LAN=tuple(map(ipaddress.IPv4Network,('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')))
WSD='http://schemas.xmlsoap.org/ws/2005/04/discovery'
A='http://schemas.xmlsoap.org/ws/2004/08/addressing'
def nets(value):
    x=tuple(ipaddress.IPv4Network(s.strip()) for s in value.split(',') if s.strip())
    if not all(any(n.subnet_of(r) for r in LAN) for n in x):
        raise ValueError('Camera networks must be private IPv4 CIDRs')
    return x
def probe(msg):
    return (f'<?xml version="1.0" encoding="utf-8"?>'
      f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:a="{A}" xmlns:d="{WSD}"'
      ' xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
      f'<s:Header><a:MessageID>{msg}</a:MessageID><a:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</a:To>'
      f'<a:Action>{WSD}/Probe</a:Action></s:Header>'
      '<s:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></s:Body></s:Envelope>').encode()
def values(node, name):
    return [x.text or '' for x in node.iter() if x.tag.rsplit('}',1)[-1]==name]
def parse_reply(packet, ip, message, allowed):
    try:
        host=ipaddress.IPv4Address(ip)
        if not any(host in x for x in allowed) or len(packet)>32000 or b'<!' in packet.upper(): return []
        root=ET.fromstring(packet)
        if message not in [v.strip() for v in values(root,'RelatesTo')]: return []
        found=[]
        for match in root.iter():
            if match.tag != '{'+WSD+'}ProbeMatch': continue
            scopes=' '.join(values(match,'Scopes')).split()
            label=next((urllib.parse.unquote(x.split('/name/',1)[1]) for x in scopes if x.startswith('onvif://www.onvif.org/name/')), '')
            label=''.join(c for c in label if c.isprintable()).strip()[:60] or 'ONVIF camera'
            for addr in ' '.join(values(match,'XAddrs')).split()[:8]:
                try:
                    p=urllib.parse.urlsplit(addr)
                    if p.scheme not in ('http','https') or p.hostname!=ip or p.username is not None or p.password is not None: continue
                    if not p.path.startswith('/') or p.path.startswith('//') or p.fragment or p.query or p.port==0 or len(addr)>512: continue
                    found.append({'name':label,'ip':ip,'endpoint':addr})
                    break
                except ValueError: continue
        return found
    except (ValueError,ET.ParseError): return []
def find(allowed, interface='', seconds=3, known=()):
    if not allowed: return []
    msg='urn:uuid:'+str(uuid.uuid4())
    result={}
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM,socket.IPPROTO_UDP) as s:
        s.setsockopt(socket.IPPROTO_IP,socket.IP_MULTICAST_TTL,1)
        s.setsockopt(socket.IPPROTO_IP,socket.IP_MULTICAST_LOOP,0)
        if interface: s.setsockopt(socket.IPPROTO_IP,socket.IP_MULTICAST_IF,socket.inet_aton(interface))
        s.bind((interface,REPLY_PORT))
        # A short list of approved hosts needs no LAN-wide multicast.
        destinations=([(str(n.network_address),GROUP[1]) for n in allowed]
                      if len(allowed)<=16 and all(n.prefixlen==32 for n in allowed) else [GROUP])
        for destination in destinations: s.sendto(probe(msg),destination)
        # Multicast is best effort. Retransmit once with the same message ID
        # inside the original timeout. A unicast fixture needs no repeat.
        retry=time.monotonic()+seconds/2 if destinations==[GROUP] else None
        end=time.monotonic()+seconds
        while len(result)<32:
            left=end-time.monotonic()
            if left<=0: break
            if retry is not None:
                delay=retry-time.monotonic()
                if delay<=0:
                    # Some cameras only answer direct discovery. Ask only
                    # explicitly configured cameras that have not answered.
                    s.sendto(probe(msg),GROUP)
                    for host in set(known)-result.keys():
                        try: address=ipaddress.IPv4Address(host)
                        except ValueError: continue
                        if any(address in n for n in allowed):
                            s.sendto(probe(msg),(str(address),GROUP[1]))
                    retry=None
                    continue
                left=min(left,delay)
            s.settimeout(left)
            try: packet,(ip,_port)=s.recvfrom(32001)
            except socket.timeout: continue
            for cam in parse_reply(packet,ip,msg,allowed):
                result[cam['ip']]=cam
            if len(result)==len(destinations) and destinations!=[GROUP]: break
    return [result[k] for k in sorted(result,key=ipaddress.IPv4Address)]
