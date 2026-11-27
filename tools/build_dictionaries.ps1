# Rebuilds dictionaries\default_IN, default_AE and default_US: the hand-written rows in dictionaries\_seed plus
# generated rows, to at least 100,000 first names, last names and addresses per country.
# Generated names are built from name parts: they look right for the country but are not a list of real names.
# Cities, states and postal prefixes are real; street and locality names are made up, and one locality always has one
# postal code. Same script = same files. Windows PowerShell only; nothing to install.
param([string]$Root = (Join-Path (Split-Path -Parent $PSScriptRoot) 'dictionaries'), [int]$Rows = 100000)
$ErrorActionPreference = 'Stop'

Add-Type -Language CSharp -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;

public class CityInfo {
    public string City, State, Prefix, District; public int Weight;
    public CityInfo(string line) {
        var p = line.Split('|');
        City = p[0]; State = p[1]; Prefix = p[2]; Weight = int.Parse(p[3]); District = p.Length > 4 ? p[4] : p[0];
    }
}

public static class DictBuilder {
    static readonly Encoding Utf8 = new UTF8Encoding(false);

    public static string[] Parts(string text) { return text.Split(','); }  // spaces matter: "al " starts Al Mansouri

    const string Vowels = "aeiouy";
    static readonly string[] Blocked = { "ii", "uu", "uo", "iu", "shit", "fuk", "fuc", "sex", "cunt", "rape", "nazi",
                                         "kill", "dick", "piss", "cock", "slut", "whore", "bitch", "porn", "anal" };

    // True for a name people could read: no odd vowel pairs, no piles of vowels or consonants, no rude words.
    static bool Readable(string name) {
        var low = name.ToLowerInvariant();
        foreach (var bad in Blocked) if (low.Contains(bad)) return false;
        foreach (var word in low.Split(' ')) {
            int vowels = 0, consonants = 0, start = 0;
            bool atStart = true;
            foreach (char ch in word) {
                bool vowel = Vowels.IndexOf(ch) >= 0;
                vowels = vowel ? vowels + 1 : 0;
                consonants = vowel ? 0 : consonants + 1;
                if (vowels > 2 || consonants > 3) return false;
                if (atStart && vowel) atStart = false;
                if (atStart) start++;
            }
            if (start > 2 && !word.StartsWith("chr") && !word.StartsWith("shy")) return false;
            if (consonants > 2) return false;
        }
        return true;
    }

    static string Pick(Random r, string[] a) { return a[r.Next(a.Length)]; }

    static string Cap(string s) {
        var words = s.Split(' ');
        for (int i = 0; i < words.Length; i++)
            if (words[i].Length > 0) words[i] = char.ToUpperInvariant(words[i][0]) + words[i].Substring(1);
        return string.Join(" ", words);
    }

    // Adds count new names; a name with three identical letters in a row, or too short or long, is skipped.
    static List<string> Names(Random r, HashSet<string> seen, string[][] parts, int count, int minLen, int maxLen) {
        var result = new List<string>(count);
        long attempts = 0, limit = count * 400L;
        while (result.Count < count) {
            if (++attempts > limit) throw new Exception("Not enough name parts: only " + result.Count + " of " + count);
            var sb = new StringBuilder();
            foreach (var part in parts) sb.Append(Pick(r, part));
            var name = Cap(sb.ToString());
            if (name.Length < minLen || name.Length > maxLen) continue;
            bool triple = false;
            for (int i = 2; i < name.Length; i++)
                if (char.ToLowerInvariant(name[i]) == char.ToLowerInvariant(name[i - 1])
                    && char.ToLowerInvariant(name[i]) == char.ToLowerInvariant(name[i - 2])) triple = true;
            if (triple || !Readable(name)) continue;
            if (seen.Add(name.ToUpperInvariant())) result.Add(name);
        }
        return result;
    }

    static List<string> Seed(string path, HashSet<string> seen) {
        var lines = File.ReadAllLines(path, Utf8).Where(x => x.Trim().Length > 0).ToList();
        foreach (var line in lines.Skip(1)) seen.Add(line.Split(',')[0].Trim().ToUpperInvariant());
        return lines;
    }

    public static void FirstNames(string seedDir, string outDir, string country, int seed, int rows,
                                  string[][] male, string[][] female) {
        var seen = new HashSet<string>();
        var lines = Seed(Path.Combine(seedDir, "first_names.csv"), seen);
        var r = new Random(seed);
        int need = Math.Max(0, rows - (lines.Count - 1));
        var m = Names(r, seen, male, need / 2, 4, 14);
        var f = Names(r, seen, female, need - need / 2, 4, 14);
        lines.AddRange(m.Select(n => n + ",M," + country + ",1"));
        lines.AddRange(f.Select(n => n + ",F," + country + ",1"));
        File.WriteAllLines(Path.Combine(outDir, "first_names.csv"), lines, Utf8);
    }

    public static void LastNames(string seedDir, string outDir, string country, int seed, int rows, string[][] parts) {
        var seen = new HashSet<string>();
        var lines = Seed(Path.Combine(seedDir, "last_names.csv"), seen);
        var r = new Random(seed);
        var names = Names(r, seen, parts, Math.Max(0, rows - (lines.Count - 1)), 4, 18);
        lines.AddRange(names.Select(n => n + "," + country + ",1"));
        File.WriteAllLines(Path.Combine(outDir, "last_names.csv"), lines, Utf8);
    }

    // Rows per city follow its weight. One locality in a city has one postal code. digits: of the postal code after
    // the prefix (0 = this country's addresses have no postal code).
    public static void Addresses(string seedDir, string outDir, string country, int seed, int rows, string[] cityLines,
                                 string[] streetNames, string[] streetTypes, string[] localityNames,
                                 string[] localityTypes, int digits, bool hasDistrict) {
        var lines = File.ReadAllLines(Path.Combine(seedDir, "addresses.csv"), Utf8).Where(x => x.Trim().Length > 0).ToList();
        var r = new Random(seed);
        var cities = cityLines.Select(c => new CityInfo(c)).ToList();
        int need = Math.Max(0, rows - (lines.Count - 1));
        var seedCodes = new Dictionary<string, string>();  // the hand-written rows decide their localities' codes
        foreach (var line in lines.Skip(1)) {
            var p = line.Split(',');
            seedCodes[p[4] + "|" + p[3]] = p[6];
        }
        int codes = 1;  // how many endings a postal code has: several localities can share one, not the reverse
        for (int i = 0; i < digits; i++) codes *= 10;
        codes -= 1;
        int total = cities.Sum(c => c.Weight);
        int done = 0;
        for (int c = 0; c < cities.Count; c++) {
            var city = cities[c];
            int share = c == cities.Count - 1 ? need - done : need * city.Weight / total;
            var used = new HashSet<string>();
            var postal = new Dictionary<string, string>();
            int count = 0, attempts = 0;
            while (count < share) {
                if (++attempts > share * 200 + 1000) throw new Exception("Not enough street names for " + city.City);
                var street = Pick(r, streetNames) + " " + Pick(r, streetTypes);
                var locality = Pick(r, localityNames) + " " + Pick(r, localityTypes);
                if (!used.Add(street + "|" + locality)) continue;
                string code;
                if (!postal.TryGetValue(locality, out code) && !seedCodes.TryGetValue(city.City + "|" + locality, out code)) {
                    int number = postal.Count % Math.Max(codes, 1) + 1;
                    code = digits == 0 ? "" : city.Prefix + number.ToString(new string('0', digits));
                }
                postal[locality] = code;
                int hi = 50 + r.Next(950);
                var row = "1," + hi + "," + street + "," + locality + "," + city.City + "," + city.State + "," + code + "," + country;
                lines.Add(row + (hasDistrict ? "," + city.District : "") + ",1");
                count++;
            }
            done += share;
        }
        File.WriteAllLines(Path.Combine(outDir, "addresses.csv"), lines, Utf8);
    }
}
'@

function P([string]$text) { ,[DictBuilder]::Parts($text) }
function Parts([string[]]$lists) { $out = New-Object 'string[][]' $lists.Count; for ($i = 0; $i -lt $lists.Count; $i++) { $out[$i] = [DictBuilder]::Parts($lists[$i]) }; ,$out }

$opt = ',,,,'  # empty choices make a part optional

# ---- India -------------------------------------------------------------------------------------------------------
$inStart = 'aa,abhi,adi,aj,ak,al,am,an,ar,as,av,ba,bha,bhu,cha,che,da,de,dha,dhi,di,ga,gi,go,gu,ha,he,hi,ja,ji,ka,ke,kha,ki,kri,ku,la,lo,ma,mi,mo,mu,na,ni,pa,pra,pri,pu,ra,re,ri,ro,ru,sa,sha,shi,shya,si,su,ta,te,thi,tu,ud,uj,va,ve,vi,ya,yo'
$inMid = "$opt,ra,ma,na,vi,ji,ni,sha,ka,ya,la,ta,da,ri,ru,me,ke,dha"
$inMale = Parts @($inStart, $inMid, 'an,ar,at,av,esh,endra,it,jit,kumar,kant,mohan,nath,pal,raj,ram,ray,th,deep,dev,dhar,lal,prakash,preet,rath,rup,sen,tej,vardhan,veer,vinay,ank,ansh,anth,ay,eer,ik,ish,ul,un,uman,ushan,akar,aman,anand,indra,ishan,iraj,mukh,pati,sagar,shankar,shekhar,sundar,vendra,yash,ghav,gesh')
$inFemale = Parts @($inStart, $inMid, 'a,ya,ni,ti,shi,ka,ika,ita,ini,ija,ina,isha,iya,ana,ala,ara,ati,avi,ee,ishi,mati,devi,lata,priya,rani,rekha,shree,sri,vathi,vani,lakshmi,kumari,mala,prabha,rupa,seema,shanti,sudha,bala,geeta,jyoti,kanta,leela,lina,maya,meena,nandini,neela,padma,radha,rati,sita,tara,usha,vidya,vina,yani')
$inLast = Parts @('agar,ahl,ayy,ban,bas,bhar,bhat,bhan,bis,bor,cha,chand,chat,chau,cho,dal,das,dat,deo,des,dhar,dwi,gan,gho,gop,gup,gur,har,iy,jag,jay,jos,kam,kan,kap,kar,kau,kha,kul,kum,lal,mal,man,meh,mis,muk,nag,nai,nam,nar,pan,par,pat,pil,pra,raj,ram,ran,rav,red,sah,sar,san,sen,sha,shar,shet,shu,sin,sri,sub,sur,tha,tiw,tri,var,vas,ven,ver,vis,yad,anand,arya,bal,bhag,chak,chit,dev,dhan,gaj,gir,hem,ind,jan,jeev,kal,kir,lak,mad,moh,nav,nil,om,pad,pur,rat,rup,sat,sid,som,tar,udi,vin,vij,yog',
  "$opt,a,e,i,u,an,ar,en,ir,ur,ee,ya,ah,al,am,as,at,av,ik,in,ol,on,or,ot",
  'wal,walia,kar,pande,sharma,varma,reddy,rao,naidu,nair,menon,pillai,iyer,iyengar,gowda,shetty,hegde,bhat,raman,rajan,swamy,murthy,sastri,nathan,dutt,gupta,kumar,lal,mani,mehta,mishra,nand,pal,pati,prasad,puri,roy,sen,sethi,singh,sinha,sood,tiwari,tripathi,vaid,yadav,patil,jain,chand,dhar,goel,mohan')
$inCities = @(
  'Mumbai|Maharashtra|400|14|Mumbai City', 'Delhi|Delhi|110|14|New Delhi', 'Bengaluru|Karnataka|560|12|Bengaluru Urban', 'Hyderabad|Telangana|500|9',
  'Chennai|Tamil Nadu|600|9', 'Kolkata|West Bengal|700|8', 'Pune|Maharashtra|411|7', 'Ahmedabad|Gujarat|380|6',
  'Jaipur|Rajasthan|302|4', 'Lucknow|Uttar Pradesh|226|4', 'Surat|Gujarat|395|4', 'Kochi|Kerala|682|3|Ernakulam', 'Nagpur|Maharashtra|440|3',
  'Indore|Madhya Pradesh|452|3', 'Bhopal|Madhya Pradesh|462|3', 'Patna|Bihar|800|3', 'Coimbatore|Tamil Nadu|641|3', 'Chandigarh|Chandigarh|160|3',
  'Visakhapatnam|Andhra Pradesh|530|3', 'Vadodara|Gujarat|390|2', 'Thiruvananthapuram|Kerala|695|2', 'Mysuru|Karnataka|570|2', 'Guwahati|Assam|781|2|Kamrup Metropolitan',
  'Bhubaneswar|Odisha|751|2|Khordha', 'Ludhiana|Punjab|141|2', 'Kanpur|Uttar Pradesh|208|2', 'Noida|Uttar Pradesh|201|2|Gautam Buddha Nagar', 'Gurugram|Haryana|122|2',
  'Madurai|Tamil Nadu|625|2', 'Nashik|Maharashtra|422|2', 'Raipur|Chhattisgarh|492|1', 'Ranchi|Jharkhand|834|1', 'Dehradun|Uttarakhand|248|1', 'Mangaluru|Karnataka|575|1|Dakshina Kannada',
  'Vijayawada|Andhra Pradesh|520|1|NTR', 'Goa|Goa|403|1|North Goa', 'Shimla|Himachal Pradesh|171|1', 'Jammu|Jammu and Kashmir|180|1', 'Amritsar|Punjab|143|1', 'Varanasi|Uttar Pradesh|221|1')
$inStreet = [DictBuilder]::Parts('Gandhi,Nehru,Patel,Ambedkar,Tagore,Subhash,Shivaji,Rajaji,Kamaraj,Vivekananda,Azad,Tilak,Bhagat Singh,Indira,Rajiv,Mahatma,Station,Market,Temple,Church,Mosque,Lake,Hospital,College,School,Garden,Park,Mill,Bazaar,Fort,Palace,Court,Post Office,Railway,Bus Stand,Ring,Airport,Outer Ring,Sector 1,Sector 2,Sector 3,Sector 4,Sector 5,Sector 6,Sector 7,Sector 8,Sector 9,Sector 10,1st,2nd,3rd,4th,5th,6th,7th,8th,9th,10th,11th,12th,Main,Cross,New,Old,East,West,North,South,Central,Green,Lotus,Rose,Jasmine,Mango,Banyan,Neem,Coconut,Teak,Ashoka,Krishna,Rama,Ganesh,Lakshmi,Saraswati,Shiva,Hanuman,Durga,Sai,Anand,Shanti,Pragati,Vikas,Unity,Liberty,Victoria,Commercial,Industrial,Residency,Cantonment,Civil Lines')
$inStreetType = [DictBuilder]::Parts('Road,Street,Marg,Lane,Main Road,Cross Road,Avenue,Path,Link Road,Colony Road')
$inLocality = [DictBuilder]::Parts('Shanti,Rajiv,Indira,Gandhi,Nehru,Patel,Ashok,Vijay,Krishna,Rama,Lakshmi,Ganesh,Sai,Anand,Prem,Sundar,Kamala,Lotus,Green,Sri,Mahaveer,Vikas,Pragati,Azad,Subhash,Sarojini,Malviya,Tilak,Model,Janata,Kalyan,Jawahar,Basant,Sector,Hari,Bhagya,Annapurna,Vasant,Navjeevan,Gokul,Pushpa,Saket,Rohini,Dwarka,Gomti,Kaveri,Godavari,Narmada,Yamuna,Ganga,Himalaya,Aravali,Nilgiri,Sahyadri,Satpura,Royal,Golden,Silver,Pearl,Diamond')
$inLocalityType = [DictBuilder]::Parts('Nagar,Colony,Layout,Extension,Puram,Vihar,Enclave,Park,Garden,Society,Town,Pet,Bagh,Gunj')

# ---- UAE ---------------------------------------------------------------------------------------------------------
$aeStart = 'ab,ah,ai,al,am,an,as,ay,ba,bi,bu,da,di,du,fa,fi,fu,gha,ghu,ha,hi,hu,ib,is,ja,ji,ju,ka,ki,ku,kha,khu,la,li,lu,ma,mi,mu,na,ni,nu,om,qa,qu,ra,ri,ru,sa,si,su,sha,shu,ta,ti,tu,tha,um,wa,wi,ya,yu,za,zi,zu'
$aeMid = "$opt,b,d,h,j,l,m,n,r,s,t,z,sh,kh,dh,ha,ma,na,ra,sa,li,mi"
$aeVowel = "$opt,a,i,u"
$aeMale = Parts @($aeStart, $aeMid, $aeVowel, 'ad,af,ah,al,am,an,ar,as,at,ath,eed,eem,een,eer,ib,id,ik,il,im,in,ir,is,iz,oud,oum,oun,our,ud,uf,ul,um,un,ur')
$aeFemale = Parts @($aeStart, $aeMid, $aeVowel, 'a,ah,aa,ia,ina,ira,ima,ila,iya,una,ura,ayla,ana,ara,ala,ama,ifa,ida,ika,iba,eefa,eena,eera,oura,ouna,ayma,aya,ana,ima')
$aeLast = Parts @('al ,al ,al ,al ,bin ,bani ,abu ,el ', 'mans,nuai,sham,mazr,hash,kaab,marr,dhah,qub,qas,suwa,falas,ketb,ghaf,jaber,shehh,zaab,neya,mehe,balo,darm,ras,hamm,hosan,zaro,tena,ahba,badw,yamm,sayeg,mula,khoo,bast,raee,mutai,naqb,tunaj,awad,harb,qamz,ahma,amir,ansa,aziz,baq,bark,bilo,dhuh,fahd,fara,fayz,ghan,habt,hadh,hajj,hame,hasa,hila,hum,ibra,jalu,jasm,kaze,kham,khal,lahm,maje,mahr,muha,nasr,nour,omra,qaid,rashd,rume,saad,salm,sult,tari,wahe,yous,zaye', "$opt,a,i,u,ha,ra,sa,la,ma,na,ya,da,wa", 'ouri,ani,awi,ari,ami,ashi,imi,iri,oubi,aibi,eri,ri,bi,ni,ki,ti,shi,li,di,si,oud,ai,ee,wi,hi,mi,zi,ji,qi,fi')
$aeCities = @('Dubai|Dubai||38', 'Abu Dhabi|Abu Dhabi||24', 'Sharjah|Sharjah||14', 'Al Ain|Abu Dhabi||8', 'Ajman|Ajman||6', 'Ras Al Khaimah|Ras Al Khaimah||5', 'Fujairah|Fujairah||3', 'Umm Al Quwain|Umm Al Quwain||2')
$aeStreet = [DictBuilder]::Parts('Sheikh Zayed,Sheikh Rashid,Sheikh Khalifa,Sheikh Mohammed,Al Wasl,Al Khail,Al Ittihad,Al Falah,Al Nahda,Al Salam,Al Saada,Al Rawda,Al Noor,Al Manara,Al Safa,Al Jazeera,Al Muroor,Al Karama,Al Rigga,Al Maktoum,Hamdan,Corniche,Airport,Khalidiya,Electra,Baniyas,Mussafah,Jumeirah,Beach,Marina,Oasis,Palm,Falcon,Pearl,Dhow,Gulf,Desert,Union,Heritage,Garden,Hessa,Umm Suqeim,Al Barsha,Al Quoz,Al Twar,Al Garhoud,Al Mina,Al Reem,Al Maha,Al Ghazal,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30')
$aeStreetType = [DictBuilder]::Parts('Street,Road,Avenue,Boulevard,Lane')
$aeLocality = [DictBuilder]::Parts('Al Barsha,Al Nahda,Al Qusais,Al Karama,Al Rashidiya,Al Warqa,Al Mizhar,Al Khalidiyah,Al Bateen,Al Mushrif,Al Muroor,Al Majaz,Al Khan,Al Taawun,Al Qasimia,Al Jurf,Al Rawda,Al Nuaimiya,Jumeirah,Deira,Bur Dubai,Mirdif,Marina,Business Bay,Mussafah,Khalifa City,Mohammed Bin Zayed,Al Reem,Yas,Saadiyat,Al Hili,Al Jimi,Al Towayya,Al Nakheel,Al Hamra,Dibba,Al Faseel,Al Raudah,Al Salamah,Al Ramla')
$aeLocalityType = [DictBuilder]::Parts('1,2,3,4,East,West,North,South,Central,Gardens,Heights,District')

# ---- United States -----------------------------------------------------------------------------------------------
$usStart = 'al,an,ar,bar,ben,bran,cal,cam,car,chan,chris,cole,dan,dar,da,de,don,dun,ed,el,em,er,ev,fin,fran,gar,gil,gray,han,har,hen,jay,jen,jon,jor,kal,kar,ken,ker,lan,lar,lau,lee,len,lin,lu,mal,mar,mat,mel,mer,mil,nat,ne,nor,ol,os,par,pen,per,pres,quin,ran,ray,reg,ren,rob,ron,ros,ry,sam,sar,sed,sel,ste,tan,tay,ter,tho,tre,val,van,ver,wal,war,wes,wil,win,zan'
$usMid = "$opt,a,e,i,o,an,en,er,in,on,ar,el,il,ri,ro,la,le,ley,ran,ren,lan,den"
$usMale = Parts @($usStart, $usMid, 'ton,den,son,ley,ard,ert,win,ric,rick,ren,ron,rew,ian,iel,ell,bert,ford,ston,field,ward,than,las,lan,lin,mond,ner,ven,vin,wood,drew,gan,dan,ey,ry,by,don,nard,land,ick')
$usFemale = Parts @($usStart, $usMid, 'a,ah,ia,ie,ey,lyn,lynn,leen,line,lia,na,nna,ne,ra,rie,sa,ssa,tte,ette,elle,ella,ina,ine,ise,anne,beth,dra,ley,ly,nie,rine,tta,via,wyn,ann,enne,lee,mae,ena,ora')
$usLast = Parts @('ash,bain,bar,bell,ben,black,bram,brad,brook,burn,cald,cart,chap,clay,cole,cran,crow,dal,dar,den,drum,dun,east,ell,farn,fair,fitz,fox,gar,glad,good,gray,green,hale,hamp,har,hart,haw,hay,hen,hill,hol,hook,hunt,ing,ken,king,kirk,lang,lock,long,lyn,mar,mead,mil,moor,nel,new,north,oak,old,pem,pen,pres,rad,red,rid,rock,ros,row,rut,sand,shel,sher,south,stan,ster,stone,sum,swift,thorn,tre,under,wal,war,wat,wel,west,wheel,white,wil,win,wood,york',
  "$opt,a,e,i,o,en,er,in,ing,ton,ley,s,ham,ford",
  'bank,berg,bourne,bridge,brook,burn,bury,by,combe,comb,cott,croft,dale,den,don,ell,er,field,ford,gate,ham,hill,holm,hurst,land,lake,ley,low,man,mere,mont,more,ness,ridge,rose,row,shaw,side,smith,son,stead,ston,ter,thorpe,ton,vale,ville,wall,ward,way,well,wick,win,wood,worth,wright',
  ',,,,s')
$usCities = @('New York|NY|100|14', 'Los Angeles|CA|900|10', 'Chicago|IL|606|7', 'Houston|TX|770|6', 'Phoenix|AZ|850|4', 'Philadelphia|PA|191|4', 'San Antonio|TX|782|3', 'San Diego|CA|921|3',
  'Dallas|TX|752|3', 'San Jose|CA|951|3', 'Austin|TX|787|3', 'Jacksonville|FL|322|2', 'Columbus|OH|432|2', 'Charlotte|NC|282|2', 'Indianapolis|IN|462|2', 'San Francisco|CA|941|3',
  'Seattle|WA|981|3', 'Denver|CO|802|2', 'Boston|MA|021|3', 'Nashville|TN|372|2', 'Portland|OR|972|2', 'Las Vegas|NV|891|2', 'Detroit|MI|482|2', 'Memphis|TN|381|1',
  'Baltimore|MD|212|2', 'Milwaukee|WI|532|1', 'Atlanta|GA|303|3', 'Miami|FL|331|3', 'Minneapolis|MN|554|2', 'Cleveland|OH|441|1')
$usStreet = [DictBuilder]::Parts('Main,Oak,Maple,Cedar,Pine,Elm,Washington,Lake,Hill,Walnut,Park,Lincoln,Jefferson,Madison,Franklin,Adams,Jackson,Monroe,Church,Spring,River,Sunset,Highland,Forest,Meadow,Willow,Birch,Cherry,Chestnut,Dogwood,Hickory,Magnolia,Poplar,Sycamore,Ridge,Valley,Center,Market,Broad,High,School,Mill,Union,Liberty,Grant,Sherman,Kennedy,Roosevelt,Wilson,Taylor,Harrison,Hamilton,Clark,Lee,College,University,Railroad,Bridge,Harbor,Bay,Ocean,Lakeview,Fairview,Riverside,Woodland,Greenwood,Glenwood,Oakwood,Pleasant,Prospect,1st,2nd,3rd,4th,5th,6th,7th,8th,9th,10th,11th,12th,13th,14th,15th,16th,17th,18th,19th,20th,21st,22nd,23rd,24th,25th')
$usStreetType = [DictBuilder]::Parts('Street,Avenue,Road,Drive,Lane,Boulevard,Court,Place,Way,Terrace')
$usLocality = [DictBuilder]::Parts('Oak,Maple,Cedar,River,Lake,Hill,Forest,Spring,Sunset,Highland,Green,West,East,North,South,Old,New,Fair,Glen,Brook,Stone,Pine,Willow,Harbor,Bay,Valley,Meadow,Lincoln,Washington,Franklin,University,College,Market,Mill,Union,Liberty,Garden,Park,Rose,Silver')
$usLocalityType = [DictBuilder]::Parts('Heights,Park,Hills,Village,Grove,Square,District,Gardens,Point,Commons,Terrace,Ridge')

function Build($profile, $country, $seed, $male, $female, $last, $cities, $street, $streetType, $locality, $localityType, $digits, $hasDistrict) {
  $source = Join-Path $Root "_seed\$profile"
  $target = Join-Path $Root $profile
  if (-not (Test-Path $target)) { [void](New-Item -ItemType Directory $target) }
  [DictBuilder]::FirstNames($source, $target, $country, $seed, $Rows, $male, $female)
  [DictBuilder]::LastNames($source, $target, $country, $seed + 1, $Rows, $last)
  [DictBuilder]::Addresses($source, $target, $country, $seed + 2, $Rows, [string[]]$cities, $street, $streetType, $locality, $localityType, $digits, $hasDistrict)
  "built $profile"
}

Build 'default_IN' 'IN' 20261101 $inMale $inFemale $inLast $inCities $inStreet $inStreetType $inLocality $inLocalityType 3 $true
Build 'default_AE' 'AE' 20261201 $aeMale $aeFemale $aeLast $aeCities $aeStreet $aeStreetType $aeLocality $aeLocalityType 0 $false
Build 'default_US' 'US' 20261301 $usMale $usFemale $usLast $usCities $usStreet $usStreetType $usLocality $usLocalityType 2 $false
