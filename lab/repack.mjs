// Optional test of the public browser builder. The candidate container exists only in RAM.
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { pathToFileURL } from 'node:url';
import { createHash } from 'node:crypto';

const check = (v, msg) => { if (!v) throw new Error(msg); };
const hash = a => createHash('sha256').update(a).digest('hex');
const cfg = JSON.parse(fs.readFileSync(0, 'utf8'));
const known = {
  'patch.js':'dd3b9bd61ff6fcee299ce82cdf65e07fac895d8607bb41e6a3b0200cef835370',
  'lzo.js':'5330999564f4890cf37bca94aa4af145e3f649965645f035969853322726a111'
};
const dir = fs.mkdtempSync(path.join(os.tmpdir(),'mp300-verify-'));
try {
  for (const [name,digest] of Object.entries(known)) {
    const data = fs.readFileSync(path.join(cfg.dir,name));
    check(hash(data)===digest, 'Unknown version of '+name);
    fs.writeFileSync(path.join(dir,name),data,{flag:'wx'});
  }
  fs.writeFileSync(path.join(dir,'package.json'),'{"type":"module"}',{flag:'wx'});
  const {buildFirmware,identify,unzipFirmware} = await import(pathToFileURL(path.join(dir,'patch.js')));
  const {decompress} = await import(pathToFileURL(path.join(dir,'lzo.js')));
  const input = fs.readFileSync(cfg.input);
  let file = new Uint8Array(input);
  if (file[0]===80 && file[1]===75) file = (await unzipFirmware(file)).data;
  check(hash(file)===cfg.original,'Input digest changed');
  const length = new DataView(file.buffer,file.byteOffset).getUint32(0x24,true);
  const image = Buffer.from(decompress(file,0x7c,length));
  const groups = [];
  for (const [at,hex] of cfg.changes) {
    const previous = groups.at(-1);
    const end = at+hex.length/2+52;
    if (previous && at-52<=previous.end) previous.end=end;
    else groups.push({begin:at-52,end});
  }
  const modified = Buffer.from(image);
  for (const [at,hex] of cfg.changes) Buffer.from(hex,'hex').copy(modified,at);
  check(hash(modified)===cfg.expected,'Unexpected change list');
  // Obtain unique search strings from the user's own firmware, never store or print them.
  const sigs = groups.map(({begin,end})=>({
    find:image.subarray(begin,end).toString('hex'),
    replace:modified.subarray(begin,end).toString('hex')
  }));
  const result = await buildFirmware(file,sigs,null);
  const meta = identify(result);
  check(meta.model==='MP-300' && meta.version==='2.5.0','Wrong model or revision');
  check(new DataView(result.buffer,result.byteOffset).getUint32(8,true)===result.length,'Bad length');
  const unpacked = decompress(result,0x7c,length);
  check(hash(unpacked)===cfg.expected,'Round trip failed');
  // bench.py uses this private pipe to extract only LZO token instructions.
  if (cfg.token_pipe) process.stdout.write(result);
  else console.log(JSON.stringify({model:meta.model,version:meta.version,unique_regions:sigs.length,
      container_bytes:result.length,unpacked_bytes:length,container_sha256:hash(result),
      reconstructed_exactly:true,output_file:false}));
} finally {
  for(const file of ['patch.js','lzo.js','package.json']){
    const p = path.join(dir,file);
    if(fs.existsSync(p)) fs.unlinkSync(p);
  }
  fs.rmdirSync(dir);
}
