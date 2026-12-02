'use strict';
const assert = require('node:assert/strict');
const {parse, connectionString} = require('../source/public/js/remote_decoder.js');
const code = Buffer.alloc(80, 251).toString('base64');
const json = '{"port":2222,"ip":"nas.example.test"}';
const direct = {kind:'direct',host:'nas.example.test',port:2222};
const remote = {kind:'remote',code};
const code2 = Buffer.alloc(80,252).toString('base64');
const chat = entries => entries.map((entry,i) => `${entry.sender || '测试联系人@微信@微信联系人'} 11/29 20:08:${String(i).padStart(2,'0')}\n${entry.body}`).join('\n\n');
let checks=0;
function equal(name, text, expected) {
  assert.deepEqual(parse(text), expected, name); checks++; console.log('PASS '+name);
}
equal('plain JSON',json,direct);
equal('host and port','nas.example.test:2222',direct);
equal('legacy space separated host and port','nas.example.test 2222',direct);
equal('alternate keys','{"hostname":"nas.example.test","ports":"2222"}',direct);
equal('IPv6','[2001:db8::1]:22',{kind:'direct',host:'2001:db8::1',port:22});
equal('remote code only',code,remote);
equal('code with a label','远程识别码：'+code,remote);
equal('URL-safe code',code.replace(/\+/g,'-').replace(/\//g,'_'),{kind:'remote',code:code.replace(/\+/g,'-').replace(/\//g,'_')});
equal('JSON followed by copied SSH credentials',json+'\n用户名：root\n密码：a  b', {...direct,username:'root',password:'a  b'});
equal('credentials before JSON','账号：root\n密码：a  b\n'+json,{...direct,username:'root',password:'a  b'});
equal('JSON with inline labeled credentials','账号:root 密码:a-b '+json,{...direct,username:'root',password:'a-b'});
equal('credentials before code','账号：root\n密码：a  b\n远程访问识别码：'+code,{...remote,username:'root',password:'a  b'});
equal('code before credentials',code+'\n用户名:root\n密码:a:#b@c=+', {...remote,username:'root',password:'a:#b@c=+'});
equal('inline labeled credentials and code','账号:root 密码:a-b 识别码:'+code,{...remote,username:'root',password:'a-b'});
equal('comma-separated labeled information','账号:root, 密码:a-b, 识别码:'+code,{...remote,username:'root',password:'a-b'});
equal('English fields','username:root\npassword:a-b\n'+code,{...remote,username:'root',password:'a-b'});
equal('NAS fields','NAS账号:root\nNAS密码:a-b\n'+code,{...remote,username:'root',password:'a-b'});
equal('three unlabelled lines','root\na  b\n'+code,{...remote,username:'root',password:'a  b'});
equal('unlabelled password resembling a host and port','root\nsecret:1234\n'+code,{...remote,username:'root',password:'secret:1234'});
equal('unlabelled password resembling a remote code','root\n'+Buffer.alloc(64,252).toString('base64')+'\n'+code,{...remote,username:'root',password:Buffer.alloc(64,252).toString('base64')});
equal('target first then unlabelled credentials',json+'\nroot\na  b',{...direct,username:'root',password:'a  b'});
equal('three tokens', 'root a-b '+code,{...remote,username:'root',password:'a-b'});
equal('three tokens with colon in password', 'root secret:1234 '+code,{...remote,username:'root',password:'secret:1234'});
equal('JSON with a code-like unlabelled password', json+'\nroot\n'+code,{...direct,username:'root',password:code});
equal('host port with credentials','nas.example.test:2222\n账号:root\n密码:a-b',{...direct,username:'root',password:'a-b'});
equal('wrapped code with credentials','账号:root\n密码:a-b\n'+code.slice(0,64)+'\n'+code.slice(64),{...remote,username:'root',password:'a-b'});
equal('JSON embedded credentials and braces in password',JSON.stringify({ip:'nas.example.test',port:2222,username:'root',password:'a{b} password:x'}),{...direct,username:'root',password:'a{b} password:x'});
equal('labeled password braces are not treated as a JSON object','密码:a{b}c\n账号:root\n'+json,{...direct,username:'root',password:'a{b}c'});
equal('empty','',{kind:'empty'});
equal('space-separated Chinese fields','账号 fixture-user\n密码 fixture-pass\n'+code,{...remote,username:'fixture-user',password:'fixture-pass'});
equal('joined Chinese password label','账号 fixture-user\n密码Fixture1234!\n'+code,{...remote,username:'fixture-user',password:'Fixture1234!'});
equal('joined Chinese username label','账号fixture-user\n密码Fixture1234!\n'+json,{...direct,username:'fixture-user',password:'Fixture1234!'});
equal('space-separated English labels','username fixture-user\npassword fixture-pass\n'+code,{...remote,username:'fixture-user',password:'fixture-pass'});
equal('equals-separated labels','账号=fixture-user\n密码=fixture-pass\n'+json,{...direct,username:'fixture-user',password:'fixture-pass'});
equal('space-separated NAS labels','NAS 账号 fixture-user\nNAS 密码 fixture-pass\n连接串 '+json,{...direct,username:'fixture-user',password:'fixture-pass'});
equal('joined password starting with punctuation','密码!a#:$=\\\n账号 fixture-user\n'+code,{...remote,username:'fixture-user',password:'!a#:$=\\'});
equal('password whitespace and punctuation preserved','账号 fixture-user\n密码 a  b:#@\\\n'+code,{...remote,username:'fixture-user',password:'a  b:#@\\'});
equal('missing colon inside password is literal','账号 fixture-user\n密码 abc 账号xyz password words\n'+code,{...remote,username:'fixture-user',password:'abc 账号xyz password words'});
equal('space-separated code label','远程识别码 '+code,remote);
equal('joined code label','识别码'+code,remote);
equal('WeChat separate messages without colons',chat([{body:code},{body:'账号 fixture-user'},{body:'密码Fixture1234!'}]),{...remote,username:'fixture-user',password:'Fixture1234!'});
equal('WeChat credentials before target',chat([{body:'密码Fixture1234!'},{body:'账号 fixture-user'},{body:json}]),{...direct,username:'fixture-user',password:'Fixture1234!'});
equal('WeChat single message with three labeled lines',chat([{body:json+'\n账号 fixture-user\n密码Fixture1234!'}]),{...direct,username:'fixture-user',password:'Fixture1234!'});
equal('WeChat explanatory messages are not credentials',chat([{body:'这台设备请帮忙看一下'},{body:code},{body:'谢谢'}]),remote);
equal('WeChat other speakers ordinary replies are ignored',chat([{sender:'甲',body:code},{sender:'乙',body:'收到，我看一下'},{sender:'甲',body:'账号 fixture-user\n密码 FixturePass!'}]),{...remote,username:'fixture-user',password:'FixturePass!'});
equal('WeChat ordinary password backslash preserved',chat([{body:code},{body:'密码FixturePass!\\'},{body:'账号 fixture-user'}]),{...remote,username:'fixture-user',password:'FixturePass!\\'});
const marked = chat([{body:code},{body:'账号 fixture-user'},{body:'密码Fixture1234!'}]).split('\n').map((line,i,lines)=>i===lines.length-1?line:line+'\\').join('\n');
equal('WeChat Markdown hard-break export',marked,{...remote,username:'fixture-user',password:'Fixture1234!'});
const markedPassword = chat([{body:code},{body:'密码FixturePass!\\'},{body:'账号 fixture-user'}]).split('\n').map((line,i,lines)=>i===lines.length-1?line:line+'\\').join('\n');
equal('Markdown export retains actual password backslash',markedPassword,{...remote,username:'fixture-user',password:'FixturePass!\\'});
equal('WeChat trailing password backslash stays literal',chat([{body:code},{body:'账号 fixture-user'},{body:'密码FixturePass!\\'}]),{...remote,username:'fixture-user',password:'FixturePass!\\'});
equal('WeChat Windows CRLF',chat([{body:code},{body:'账号 fixture-user'},{body:'密码Fixture1234!'}]).replace(/\n/g,'\r\n'),{...remote,username:'fixture-user',password:'Fixture1234!'});
equal('WeChat full date and independent timestamps','测试联系人 2026-11-29 20:07:26\n'+code+'\n20:08:04\n账号 fixture-user\n2026/11/29 20:08:13\n密码Fixture1234!',{...remote,username:'fixture-user',password:'Fixture1234!'});
equal('WeChat wrapped code',chat([{body:code.slice(0,64)+'\n'+code.slice(64)},{body:'账号 fixture-user\n密码Fixture1234!'}]),{...remote,username:'fixture-user',password:'Fixture1234!'});
equal('WeChat base64-shaped password is not a target',chat([{body:code},{body:'账号 fixture-user'},{body:'密码'+code2}]),{...remote,username:'fixture-user',password:code2});
const choices = [
 {...remote,username:'first-user',password:'FirstPass!',sender:'甲'},
 {kind:'remote',code:code2,username:'second-user',password:'SecondPass!',sender:'乙'}
];
equal('WeChat multiple senders offer paired groups',chat([{sender:'甲',body:code},{sender:'乙',body:code2},{sender:'甲',body:'账号 first-user\n密码FirstPass!'},{sender:'乙',body:'账号 second-user\n密码SecondPass!'}]),{kind:'choice',choices,message:'检测到多组连接信息，请选择要填入的一组'});
equal('WeChat same sender multiple target-first groups',chat([{sender:'甲',body:code},{sender:'甲',body:'账号 first-user\n密码FirstPass!'},{sender:'甲',body:code2},{sender:'甲',body:'账号 second-user\n密码SecondPass!'}]),{kind:'choice',choices:[choices[0],{...choices[1],sender:'甲'}],message:'检测到多组连接信息，请选择要填入的一组'});
equal('WeChat repeated target shares one set of credentials',chat([{body:code},{body:'账号 fixture-user\n密码Fixture1234!'},{body:code}]),{...remote,username:'fixture-user',password:'Fixture1234!'});
for(const [name,text] of [
 ['partial JSON','{"ip":"nas.test","port":'],
 ['out-of-range port','{"ip":"nas.test","port":65536}'],
 ['noninteger port','{"ip":"nas.test","port":"22abc"}'],
 ['host injection','{"ip":"nas.test;calc","port":22}'],
 ['only credentials with a base64-like password','账号:root\n密码:'+code],
 ['two codes',code+'\n'+Buffer.alloc(80,252).toString('base64')],
 ['two addresses',json+'\n{"ip":"other.test","port":22}'],
 ['short arbitrary text','root secret'],
 ['two conflicting usernames','账号:root\n用户名:admin\n'+json],
 ['duplicate JSON targets with conflicting credentials',JSON.stringify({ip:'nas.example.test',port:2222,username:'first-user'})+'\n'+JSON.stringify({ip:'nas.example.test',port:2222,username:'second-user'})],
 ['WeChat duplicate JSON targets with conflicting credentials',chat([{body:JSON.stringify({ip:'nas.example.test',port:2222,password:'FirstPass!'})},{body:JSON.stringify({ip:'nas.example.test',port:2222,password:'SecondPass!'})}])],
 ['WeChat credentials-only code-like password',chat([{body:'账号 fixture-user'},{body:'密码'+code}])],
 ['WeChat conflicting credentials',chat([{body:code},{body:'账号 first-user'},{body:'账号 second-user'}])],
 ['WeChat cross-sender credentials are ambiguous',chat([{sender:'甲',body:code},{sender:'乙',body:'账号 fixture-user\n密码FixturePass!'}])],
 ['WeChat credentials before second target do not silently replace the first',chat([{body:code},{body:'账号 first-user\n密码FirstPass!'},{body:'账号 second-user\n密码SecondPass!'},{body:code2}])],
 ['WeChat multiple targets in one message cannot be paired',chat([{body:code+'\n'+code2},{body:'账号 fixture-user\n密码FixturePass!'}])],
]) {
 assert.equal(parse(text).kind,'incomplete',name);checks++;console.log('PASS '+name);
}
assert.equal(connectionString('nas.example.test',2222),json);
checks++;
console.log('Parser checks passed: '+checks);

