"""Small ONVIF client; camera traffic never leaves the configured LAN endpoint."""
import time, base64, hashlib, html, os, datetime, urllib.request, urllib.parse
from xml.etree import ElementTree as ET

N = {'ev':'http://www.onvif.org/ver10/events/wsdl', 'wsa':'http://www.w3.org/2005/08/addressing',
     'wsnt':'http://docs.oasis-open.org/wsn/b-2','dev':'http://www.onvif.org/ver10/device/wsdl','med':'http://www.onvif.org/ver10/media/wsdl',
     'ptz':'http://www.onvif.org/ver20/ptz/wsdl','sch':'http://www.onvif.org/ver10/schema',
     's':'http://www.w3.org/2003/05/soap-envelope',
     'wsse':'http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd',
     'wsu':'http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd'}
class PresetError(ValueError):
    pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs): return None
def esc(s): return html.escape(str(s), quote=True)
def list_local(node, local): return [x for x in node.iter() if x.tag.rsplit('}',1)[-1]==local]
def first(node, local, fallback=''):
    m=list_local(node,local)
    return (m[0].text or fallback) if m else fallback

class Client:
    def __init__(self, cam):
        self.url=cam['onvif']; self.user=cam['onvif_user']; self.pw=cam['onvif_password']
        pm=urllib.request.HTTPPasswordMgrWithDefaultRealm()
        pm.add_password(None,urllib.parse.urljoin(self.url,'/'),self.user,self.pw)
        self.open=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect(),urllib.request.HTTPDigestAuthHandler(pm))
    def call(self, url, ns, op, payload='', *, header='', action=None, timeout=4):
        nonce=os.urandom(16)
        ts=datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        dg=base64.b64encode(hashlib.sha1(nonce+ts.encode()+self.pw.encode()).digest()).decode()
        dec=' '.join(f'xmlns:{k}="{v}"' for k,v in N.items())
        auth=f"""<wsse:Security s:mustUnderstand="1"><wsse:UsernameToken>
          <wsse:Username>{esc(self.user)}</wsse:Username>
          <wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{dg}</wsse:Password>
          <wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{base64.b64encode(nonce).decode()}</wsse:Nonce>
          <wsu:Created>{ts}</wsu:Created></wsse:UsernameToken></wsse:Security>""" if self.user else ''
        body=f'<s:Envelope {dec}><s:Header>{auth}{header}</s:Header><s:Body><{ns}:{op}>{payload}</{ns}:{op}></s:Body></s:Envelope>'
        action=action or f'{N[ns]}/{op}'
        req=urllib.request.Request(url,body.encode(),{'Content-Type':f'application/soap+xml; charset=utf-8; action="{action}"'})
        with self.open.open(req,timeout=timeout) as response:
            raw=response.read(524289)
        if len(raw)>524288 or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper(): raise ValueError('Unsafe camera response')
        tree=ET.fromstring(raw)
        if list_local(tree,'Fault'): raise ValueError('ONVIF camera returned a fault')
        return tree
    def endpoints(self):
        caps=self.call(self.url,'dev','GetCapabilities','<dev:Category>All</dev:Category>')
        base=urllib.parse.urlsplit(self.url)
        ep={}
        for part in ('Media','PTZ','Events'):
            for node in list_local(caps,part):
                xa=node.get('XAddr') or first(node,'XAddr')
                if not xa: continue
                loc=urllib.parse.urlsplit(xa)
                if not loc.path.startswith('/') or loc.path.startswith('//'): continue
                ep[part]=urllib.parse.urlunsplit((base.scheme,base.netloc,loc.path,'',''))
                break
        return ep
    def info(self):
        ep=self.endpoints()
        result={'profiles':[],'presets':[],'ptz':False}
        try:
            d=self.call(self.url,'dev','GetDeviceInformation')
            result.update({k:first(d,k) for k in ('Manufacturer','Model','FirmwareVersion')})
        except Exception: pass
        if not ep.get('Media'): return result
        p=self.call(ep['Media'],'med','GetProfiles')
        for n in list_local(p,'Profiles'):
            if not n.get('token'): continue
            enc=list_local(n,'VideoEncoderConfiguration')
            result['profiles'].append({'token':n.get('token'),'name':first(n,'Name',n.get('token')),
                 'encoding':first(enc[0],'Encoding') if enc else '',
                 'width':first(enc[0],'Width') if enc else '',
                 'height':first(enc[0],'Height') if enc else '',
                 'zoom':bool(list_local(n,'DefaultContinuousZoomVelocitySpace') or list_local(n,'ZoomLimits')),
                 'relative':first(n,'DefaultRelativePanTiltTranslationSpace').endswith('/TranslationGenericSpace'),
                 'ptz':bool(ep.get('PTZ') and list_local(n,'PTZConfiguration'))})
        result['ptz']=any(p['ptz'] for p in result['profiles'])
        return result
    def streams(self):
        ep=self.endpoints()
        if 'Media' not in ep: raise ValueError('No Media1 endpoint')
        media=ep['Media']; profiles=self.call(media,'med','GetProfiles')
        by_size=[]
        for n in list_local(profiles,'Profiles')[:16]:
            token=n.get('token')
            cfg=list_local(n,'VideoEncoderConfiguration')
            if not token or not cfg: continue
            try: area=int(first(cfg[0],'Width'))*int(first(cfg[0],'Height'))
            except ValueError: continue
            by_size.append((area,token,bool(list_local(n,'PTZConfiguration')),first(cfg[0],'Encoding').strip().lower()))
        if not by_size: raise ValueError('No video profiles')
        by_size.sort(reverse=True)
        def uri(token):
            setup='<med:StreamSetup><sch:Stream>RTP-Unicast</sch:Stream><sch:Transport><sch:Protocol>RTSP</sch:Protocol></sch:Transport></med:StreamSetup>'
            res=self.call(media,'med','GetStreamUri',setup+f'<med:ProfileToken>{esc(token)}</med:ProfileToken>')
            returned=urllib.parse.urlsplit(first(res,'Uri'))
            host=urllib.parse.urlsplit(self.url).hostname
            if returned.scheme!='rtsp' or returned.hostname!=host or not returned.path.startswith('/') or returned.fragment:
                raise ValueError('Unsupported stream URI')
            # Credentials came from the authenticated browser, not from camera-advertised URLs.
            return urllib.parse.urlunsplit(('rtsp',host+(f':{returned.port}' if returned.port else ''),returned.path,returned.query,''))
        main=uri(by_size[0][1]); sub=''
        if len(by_size)>1 and by_size[-1][0]<by_size[0][0]:
            try: sub=uri(by_size[-1][1])
            except Exception: pass
        return {'main':main,'sub':sub,'profile':next((token for _,token,ptz,_ in by_size if ptz and ep.get('PTZ')),''),
                'main_codec':by_size[0][3],'sub_codec':by_size[-1][3] if sub else ''}
    def _presets(self, url, tag):
        reply=self.call(url,'ptz','GetPresets',tag)
        return [{'token':p.get('token'),'name':first(p,'Name',p.get('token'))}
                for p in list_local(reply,'Preset') if p.get('token')]

    def _preset_limit(self, ep, profile):
        # A camera may expose more than one physical PTZ head. Only accept
        # capacity advertised for the node attached to this media profile.
        profiles=self.call(ep['Media'],'med','GetProfiles')
        for p in list_local(profiles,'Profiles'):
            if p.get('token')!=profile: continue
            for cfg in list_local(p,'PTZConfiguration'):
                node=first(cfg,'NodeToken')
                if not node: continue
                nodes=self.call(ep['PTZ'],'ptz','GetNodes')
                for n in list_local(nodes,'PTZNode'):
                    if n.get('token')==node:
                        return max(0,int(first(n,'MaximumNumberOfPresets','0')))
        return 0

    def preset_menu(self, profile, admin, change=None):
        ep=self.endpoints()
        if 'PTZ' not in ep: raise PresetError('This camera has no PTZ controls.')
        url=ep['PTZ']
        tag=f'<ptz:ProfileToken>{esc(profile)}</ptz:ProfileToken>'
        items=self._presets(url,tag)
        limit=0
        if admin:
            try: limit=self._preset_limit(ep,profile)
            except (KeyError,ValueError,OSError,ET.ParseError): pass
        result=dict(presets=items,limit=limit)
        if change is None: return result
        if not admin or not limit: raise PresetError('Saving presets is unavailable for this profile.')
        token=change.get('preset','')
        remove=change.get('remove') is True
        if remove and not token: raise PresetError('Select a preset to delete.')
        name=change['name'] if token else change['name'].strip()
        if not name: raise PresetError('Enter a name for this position.')
        if token:
            if change.get('confirm') is not True:
                raise PresetError('Confirm the change to this position.')
            if not any(p['token']==token and p['name']==name for p in items):
                raise PresetError('This preset changed. Reopen the preset list.')
        else:
            if len(name)>32: raise PresetError('Use up to 32 characters.')
            if len(items)>=limit: raise PresetError('The camera has no free presets.')
            if any(p['name'].strip().casefold()==name.casefold() for p in items):
                raise PresetError('That name is in use. Pick another or update the existing position.')
        if remove:
            try:
                self.call(url,'ptz','RemovePreset',tag+f'<ptz:PresetToken>{esc(token)}</ptz:PresetToken>')
                current=self._presets(url,tag)
            except Exception:
                raise PresetError('Deletion unconfirmed. Reopen presets to check. Some camera slots are protected.') from None
            if any(p['token']==token for p in current):
                raise PresetError('The preset is still on the camera. This slot may be protected.')
            return dict(presets=current,limit=limit,removed=token)
        payload=tag+f'<ptz:PresetName>{esc(name)}</ptz:PresetName>'
        if token: payload+=f'<ptz:PresetToken>{esc(token)}</ptz:PresetToken>'
        # Never retry a write after a timeout. The camera may have saved it.
        try:
            reply=self.call(url,'ptz','SetPreset',payload)
            saved=first(reply,'PresetToken')
            current=self._presets(url,tag)
        except Exception:
            raise PresetError('Save unconfirmed. Reopen presets to check before retrying.') from None
        found=next((p for p in current if p['token']==saved),None)
        if not found or (token and saved!=token) or (not token and any(p['token']==saved for p in items)):
            raise PresetError('The camera did not confirm the new position. Reopen presets to check.')
        return dict(presets=current,limit=limit,saved=found)

    def action(self, action, profile, payload):
        ep=self.endpoints()
        if 'PTZ' not in ep: raise ValueError('This camera did not advertise ONVIF PTZ')
        tag=f'<ptz:ProfileToken>{esc(profile)}</ptz:ProfileToken>'
        if action=='step':
            # A normalized translation is independent of network latency and
            # motor startup time. Never retry a potentially completed move.
            x,y=payload.get('x',0),payload.get('y',0)
            # Tilt spans a smaller physical arc than pan on indoor PTZ heads.
            steps={'fine':.04,'normal':.105,'large':.225} if y else {'fine':.012,'normal':.035,'large':.075}
            distance=steps.get(payload.get('step','fine'))
            if not distance or (x,y) not in ((1,0),(-1,0),(0,1),(0,-1)):
                raise ValueError('Invalid PTZ step')
            translation=f'<ptz:Translation><sch:PanTilt x="{x*distance}" y="{y*distance}"/></ptz:Translation>'
            self.call(ep['PTZ'],'ptz','RelativeMove',tag+translation)
        elif action=='move':
            pulse={'fine':.22,'normal':.38,'large':.6}.get(payload.get('step','fine'),.22)
            def axis(k): return max(-.42,min(.42,float(payload.get(k,0))))
            x,y,z=map(axis,('x','y','z'))
            axes=(f'<sch:PanTilt x="{x}" y="{y}"/>' if x or y else '')+(f'<sch:Zoom x="{z}"/>' if z else '')
            if not axes: raise ValueError('No PTZ movement was specified')
            dest=f'<ptz:Velocity>{axes}</ptz:Velocity>'
            started=time.monotonic()
            try:
                self.call(ep['PTZ'],'ptz','ContinuousMove',tag+dest+'<ptz:Timeout>PT1S</ptz:Timeout>')
                # Count the network round trip toward the pulse. The camera-side
                # timeout still bounds motion if the explicit Stop cannot arrive.
                time.sleep(max(0,pulse-(time.monotonic()-started)))
            finally:
                self.call(ep['PTZ'],'ptz','Stop',tag+'<ptz:PanTilt>true</ptz:PanTilt><ptz:Zoom>true</ptz:Zoom>')
        elif action=='stop':
            self.call(ep['PTZ'],'ptz','Stop',tag+'<ptz:PanTilt>true</ptz:PanTilt><ptz:Zoom>true</ptz:Zoom>')
        elif action=='presets':
            return self._presets(ep['PTZ'],tag)
        elif action=='goto':
            token=esc(payload.get('preset',''))
            self.call(ep['PTZ'],'ptz','GotoPreset',tag+f'<ptz:PresetToken>{token}</ptz:PresetToken>')
        else: raise ValueError('Unknown PTZ action')
        return []
